"""Admin CLI: `python -m evalforge_api.cli <command>`.

Key management is deliberately CLI-only (run inside the api container): there is no user
auth yet, so exposing key creation over HTTP would let anyone mint keys.
"""

import argparse
import asyncio
import json
import sys
import uuid
from dataclasses import asdict
from pathlib import Path

from arq import create_pool
from arq.connections import RedisSettings
from sqlalchemy import select

from evalforge_api.auth import get_or_create_project, issue_key, revoke_key
from evalforge_api.datasets import DatasetError, add_version, parse_upload
from evalforge_api.db import get_engine, get_sessionmaker
from evalforge_api.experiments import (
    ExperimentError,
    create_experiment,
    enqueue,
    load_items,
    summarize,
)
from evalforge_api.log_config import configure_logging
from evalforge_api.models import ApiKey, Dataset, Experiment, Project
from evalforge_api.scoring.judge import (
    DbJudgeCache,
    JudgeClient,
    JudgeQuotaExhausted,
    LLMJudge,
)
from evalforge_api.scoring.runner import parse_scorers, score_app_version
from evalforge_api.settings import get_settings


async def _create_key(project_name: str, key_name: str) -> int:
    async with get_sessionmaker()() as session, session.begin():
        project = await get_or_create_project(session, project_name)
        issued = await issue_key(session, project, key_name)
    print(f"project:    {project_name} ({issued.project_id})")
    print(f"key id:     {issued.id}")
    print("api key (shown once, store it now):")
    print(issued.raw)
    return 0


async def _list_keys(project_name: str) -> int:
    async with get_sessionmaker()() as session:
        rows = await session.execute(
            select(ApiKey)
            .join(Project, Project.id == ApiKey.project_id)
            .where(Project.name == project_name)
            .order_by(ApiKey.created_at)
        )
        for (key,) in rows:
            state = f"revoked {key.revoked_at:%Y-%m-%d}" if key.revoked_at else "active"
            print(f"{key.id}  {key.prefix}…  {key.name:<20} {state}")
    return 0


async def _revoke(key_id: str) -> int:
    async with get_sessionmaker()() as session, session.begin():
        ok = await revoke_key(session, uuid.UUID(key_id))
    print("revoked" if ok else "no active key with that id")
    return 0 if ok else 1


async def _import_dataset(project_name: str, name: str, path: Path, fmt: str, mode: str) -> int:
    """Create the dataset if needed and write a new version from a file."""
    try:
        items = parse_upload(path.read_bytes(), fmt)  # type: ignore[arg-type]
    except DatasetError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    async with get_sessionmaker()() as session, session.begin():
        project = await get_or_create_project(session, project_name)
        ds = await session.scalar(
            select(Dataset).where(Dataset.project_id == project.id, Dataset.name == name)
        )
        if ds is None:
            ds = Dataset(project_id=project.id, name=name)
            session.add(ds)
            await session.flush()
        v = await add_version(session, ds, items, mode=mode, note=f"import {path.name}")  # type: ignore[arg-type]
    print(f"dataset {name!r} in {project_name!r}: version {v.version}, {v.item_count} items")
    return 0


async def _score(args: argparse.Namespace) -> int:
    """Score an app version's traces against a dataset; prints a JSON summary."""
    configure_logging(get_settings().log_level, stream=sys.stderr)
    scorers = parse_scorers(args.scorers.split(","))
    judge = client = None
    if any(s.startswith("judge:") for s in scorers):
        settings = get_settings()
        if settings.gemini_api_key is None:
            print("error: GEMINI_API_KEY is not set", file=sys.stderr)
            return 1
        client = JudgeClient(
            settings.judge_base_url,
            settings.gemini_api_key.get_secret_value(),
            settings.judge_model,
            rpm=settings.judge_rpm,
        )
        judge = LLMJudge(client, DbJudgeCache(get_sessionmaker()))
    try:
        async with get_sessionmaker()() as session:
            report = await score_app_version(
                session,
                project=args.project,
                dataset=args.dataset,
                app_version=args.app_version,
                scorers=scorers,
                judge=judge,
                limit=args.limit,
                concurrency=args.concurrency,
            )
    except JudgeQuotaExhausted as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    finally:
        if client is not None:
            await client.aclose()
    summary = asdict(report)
    rows = summary.pop("rows")
    if args.out:
        lines = (json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
        Path(args.out).write_text("".join(lines), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0


async def _experiment(args: argparse.Namespace) -> int:
    """Create an experiment, queue it for the worker, and optionally wait for the result."""
    async with get_sessionmaker()() as session, session.begin():
        ds = await session.scalar(
            select(Dataset)
            .join(Project, Project.id == Dataset.project_id)
            .where(Project.name == args.project, Dataset.name == args.dataset)
        )
        if ds is None:
            print(f"error: no dataset {args.dataset!r} in {args.project!r}", file=sys.stderr)
            return 1
        try:
            exp = await create_experiment(
                session,
                dataset=ds,
                name=args.name,
                target=args.target,
                target_config=json.loads(args.config),
                scorers=args.scorers.split(","),
                concurrency=args.concurrency,
            )
        except ExperimentError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    queue = await create_pool(RedisSettings.from_dsn(get_settings().redis_url))
    try:
        await enqueue(queue, exp.id)
    finally:
        await queue.aclose()
    print(f"experiment {exp.id} queued", file=sys.stderr)
    if not args.wait:
        print(exp.id)
        return 0
    while True:
        await asyncio.sleep(5)
        async with get_sessionmaker()() as session:
            e = await session.get(Experiment, exp.id)
            items = await load_items(session, exp.id)
        assert e is not None
        summary = summarize(e.scorers, items)
        c = summary.counts
        print(f"  {e.status}: {c['done']}/{c['total']} done, {c['error']} errors", file=sys.stderr)
        if e.status in ("completed", "failed"):
            out = {"id": str(e.id), "name": e.name, "status": e.status, "error": e.error}
            print(json.dumps(out | asdict(summary), indent=2, default=str))
            return 0 if e.status == "completed" else 1


async def _main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="evalforge-admin")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("create-key", help="create a project if needed and issue an API key")
    p.add_argument("--project", required=True)
    p.add_argument("--name", default="default")
    p = sub.add_parser("list-keys")
    p.add_argument("--project", required=True)
    p = sub.add_parser("revoke-key")
    p.add_argument("key_id")
    p = sub.add_parser("import-dataset", help="create/extend a dataset from a CSV/JSON(L) file")
    p.add_argument("--project", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--file", required=True, type=Path)
    p.add_argument("--format", choices=["csv", "json", "jsonl"], required=True)
    p.add_argument("--mode", choices=["append", "replace"], default="append")
    p = sub.add_parser("score", help="score an app version's traces against a dataset")
    p.add_argument("--project", required=True)
    p.add_argument("--dataset", required=True)
    p.add_argument("--app-version", required=True)
    p.add_argument("--scorers", default="f1,exact_match", help="e.g. f1,judge:correctness")
    p.add_argument("--limit", type=int)
    p.add_argument("--concurrency", type=int, default=4, help="items scored at once")
    p.add_argument("--out", help="write per-item rows as JSONL")
    p = sub.add_parser("experiment", help="run a dataset through a target in the worker")
    p.add_argument("--project", required=True)
    p.add_argument("--dataset", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--target", default="sample_app")
    p.add_argument("--config", default="{}", help='target config JSON, e.g. {"version": "A"}')
    p.add_argument("--scorers", default="f1,exact_match")
    p.add_argument("--concurrency", type=int, default=4)
    p.add_argument("--wait", action="store_true", help="wait and print the summary")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "create-key":
            return await _create_key(args.project, args.name)
        if args.cmd == "list-keys":
            return await _list_keys(args.project)
        if args.cmd == "import-dataset":
            return await _import_dataset(args.project, args.name, args.file, args.format, args.mode)
        if args.cmd == "score":
            return await _score(args)
        if args.cmd == "experiment":
            return await _experiment(args)
        return await _revoke(args.key_id)
    finally:
        await get_engine().dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(_main(sys.argv[1:])))
