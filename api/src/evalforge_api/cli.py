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
from typing import Any

from arq import create_pool
from arq.connections import RedisSettings
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from evalforge_api.auth import get_or_create_project, issue_key, revoke_key
from evalforge_api.datasets import DatasetError, add_version, parse_upload
from evalforge_api.db import get_engine, get_sessionmaker
from evalforge_api.experiments import (
    ExperimentError,
    compare,
    create_experiment,
    enqueue,
    load_items,
    summarize,
)
from evalforge_api.gate import EXIT_CODES, decide, render_markdown
from evalforge_api.log_config import configure_logging
from evalforge_api.models import (
    ApiKey,
    Dataset,
    DatasetItem,
    Experiment,
    ExperimentItem,
    JudgeCacheEntry,
    Project,
)
from evalforge_api.scoring.judge import (
    RUBRICS,
    DbJudgeCache,
    JudgeClient,
    JudgeQuotaExhausted,
    LLMJudge,
    cache_key,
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


async def _dataset(project: str, name: str) -> Dataset | None:
    async with get_sessionmaker()() as session:
        return await session.scalar(
            select(Dataset)
            .join(Project, Project.id == Dataset.project_id)
            .where(Project.name == project, Dataset.name == name)
        )


async def _queue_experiment(
    ds: Dataset,
    *,
    name: str,
    target: str,
    config: dict[str, Any],
    scorers: list[str],
    concurrency: int,
) -> uuid.UUID:
    async with get_sessionmaker()() as session, session.begin():
        exp = await create_experiment(
            session,
            dataset=ds,
            name=name,
            target=target,
            target_config=config,
            scorers=scorers,
            concurrency=concurrency,
        )
    queue = await create_pool(RedisSettings.from_dsn(get_settings().redis_url))
    try:
        await enqueue(queue, exp.id)
    finally:
        await queue.aclose()
    print(f"experiment {exp.name} {exp.id} queued", file=sys.stderr)
    return exp.id


async def _wait(exp_ids: list[uuid.UUID]) -> list[tuple[Experiment, list[ExperimentItem]]]:
    """Poll until every experiment has finished; return each with its items."""
    while True:
        await asyncio.sleep(2)
        done = []
        async with get_sessionmaker()() as session:
            for i in exp_ids:
                e = await session.get(Experiment, i)
                assert e is not None
                done.append((e, await load_items(session, i)))
        for e, items in done:
            c = summarize(e.scorers, items).counts
            print(
                f"  {e.name} {e.status}: {c['done']}/{c['total']} done, {c['error']} errors",
                file=sys.stderr,
            )
        if all(e.status in ("completed", "failed") for e, _ in done):
            return done


async def _experiment(args: argparse.Namespace) -> int:
    """Create an experiment, queue it for the worker, and optionally wait for the result."""
    ds = await _dataset(args.project, args.dataset)
    if ds is None:
        print(f"error: no dataset {args.dataset!r} in {args.project!r}", file=sys.stderr)
        return 1
    try:
        exp_id = await _queue_experiment(
            ds,
            name=args.name,
            target=args.target,
            config=json.loads(args.config),
            scorers=args.scorers.split(","),
            concurrency=args.concurrency,
        )
    except ExperimentError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if not args.wait:
        print(exp_id)
        return 0
    [(e, items)] = await _wait([exp_id])
    out = {"id": str(e.id), "name": e.name, "status": e.status, "error": e.error}
    print(json.dumps(out | asdict(summarize(e.scorers, items)), indent=2, default=str))
    return 0 if e.status == "completed" else 1


async def _gate(args: argparse.Namespace) -> int:
    """Run baseline and candidate through the worker, compare, and print a Markdown report.
    Exit 0 = pass, 1 = a blocking scorer regressed, 2 = the gate could not decide."""
    ds = await _dataset(args.project, args.dataset)
    if ds is None:
        print(f"error: no dataset {args.dataset!r} in {args.project!r}", file=sys.stderr)
        return EXIT_CODES["error"]
    scorers = args.scorers.split(",")
    block = args.block.split(",")
    if missing := [b for b in block if b not in scorers]:
        print(f"error: blocking scorers {missing} are not in --scorers", file=sys.stderr)
        return EXIT_CODES["error"]
    configs = {"baseline": json.loads(args.baseline), "candidate": json.loads(args.candidate)}
    try:
        ids = [
            await _queue_experiment(
                ds,
                name=f"gate-{role}",
                target=args.target,
                config=cfg,
                scorers=scorers,
                concurrency=args.concurrency,
            )
            for role, cfg in configs.items()
        ]
    except ExperimentError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_CODES["error"]
    (b, b_items), (c, c_items) = await _wait(ids)
    cmp = compare(
        b, b_items, c, c_items, threshold=args.threshold, item_threshold=args.item_threshold
    )
    result = decide(b, b_items, c, c_items, cmp, block=block)
    label = lambda cfg: f"`{args.target} {json.dumps(cfg, sort_keys=True)}`"  # noqa: E731
    print(
        render_markdown(
            result,
            base_label=label(configs["baseline"]),
            candidate_label=label(configs["candidate"]),
            dataset_label=f"`{args.dataset}` ({len(c_items)} items)",
        )
    )
    return EXIT_CODES[result.status]


async def _export_verdicts(args: argparse.Namespace) -> int:
    """Print (JSONL) the cached judge verdicts for every output of the replayed experiments on
    a dataset: the verdicts CI needs, since it has no judge key."""
    ds = await _dataset(args.project, args.dataset)
    if ds is None:
        print(f"error: no dataset {args.dataset!r} in {args.project!r}", file=sys.stderr)
        return 1
    model = get_settings().judge_model
    rows: dict[str, JudgeCacheEntry] = {}
    missing = 0
    async with get_sessionmaker()() as session:
        exps = await session.scalars(
            select(Experiment).where(
                Experiment.dataset_id == ds.id, Experiment.status == "completed"
            )
        )
        for e in exps:
            if not (e.target_config or {}).get("replay"):
                continue
            pairs = await session.execute(
                select(ExperimentItem, DatasetItem)
                .join(DatasetItem, DatasetItem.id == ExperimentItem.dataset_item_id)
                .where(ExperimentItem.experiment_id == e.id, ExperimentItem.status == "done")
            )
            for item, data in pairs.tuples():
                for spec in e.scorers:
                    kind, _, rubric = spec.partition(":")
                    if kind != "judge":
                        continue
                    key = cache_key(
                        RUBRICS[rubric], data.input, item.output, data.expected_output, model
                    )
                    if key in rows:
                        continue
                    if (row := await session.get(JudgeCacheEntry, key)) is None:
                        missing += 1
                    else:
                        rows[key] = row
    for key in sorted(rows):
        r = rows[key]
        print(
            json.dumps(
                {
                    "key": key,
                    "judge_model": r.judge_model,
                    "rubric_name": r.rubric_name,
                    "score": r.score,
                    "rationale": r.rationale,
                },
                ensure_ascii=False,
            )
        )
    print(f"exported {len(rows)} verdicts ({missing} outputs without one)", file=sys.stderr)
    return 1 if missing else 0


async def _import_verdicts(path: Path) -> int:
    rows = [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    async with get_sessionmaker()() as session, session.begin():
        for r in rows:
            await session.execute(
                insert(JudgeCacheEntry)
                .values(
                    **{k: r[k] for k in ("key", "judge_model", "rubric_name", "score", "rationale")}
                )
                .on_conflict_do_nothing(index_elements=[JudgeCacheEntry.key])
            )
    print(f"imported {len(rows)} judge verdicts from {path.name}", file=sys.stderr)
    return 0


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
    p = sub.add_parser("gate", help="release gate: baseline vs candidate, exit 1 on regression")
    p.add_argument("--project", required=True)
    p.add_argument("--dataset", required=True)
    p.add_argument("--target", default="sample_app")
    p.add_argument("--baseline", required=True, help="baseline target config JSON")
    p.add_argument("--candidate", required=True, help="candidate target config JSON")
    p.add_argument("--scorers", default="f1,exact_match,judge:correctness")
    p.add_argument("--block", default="f1,judge:correctness", help="scorers that fail the gate")
    p.add_argument("--threshold", type=float, default=0.05)
    p.add_argument("--item-threshold", type=float, default=0.1)
    p.add_argument("--concurrency", type=int, default=4)
    p = sub.add_parser("export-verdicts", help="JSONL of judge verdicts for replayed experiments")
    p.add_argument("--project", required=True)
    p.add_argument("--dataset", required=True)
    p = sub.add_parser("import-verdicts", help="load recorded judge verdicts into the cache")
    p.add_argument("file", type=Path)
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
        if args.cmd == "gate":
            return await _gate(args)
        if args.cmd == "export-verdicts":
            return await _export_verdicts(args)
        if args.cmd == "import-verdicts":
            return await _import_verdicts(args.file)
        return await _revoke(args.key_id)
    finally:
        await get_engine().dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(_main(sys.argv[1:])))
