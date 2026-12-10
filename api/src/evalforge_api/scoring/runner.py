"""Score an app version's existing traces against a dataset (Phase 3 scoring report).

Traces are matched to dataset items on a metadata key (default `question_id`); the latest
trace per item wins. Phase 4 experiments will link outputs to items directly.
"""

import asyncio
import logging
import statistics
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from evalforge_api.datasets import latest_version
from evalforge_api.models import Dataset, DatasetItem, Project, Trace
from evalforge_api.scoring.code import CODE_SCORERS, run_code_scorer
from evalforge_api.scoring.judge import (
    RUBRICS,
    JudgeConfigError,
    JudgeError,
    JudgeQuotaExhausted,
    LLMJudge,
    check_judge_family,
)

log = logging.getLogger(__name__)


@dataclass
class ScoreReport:
    project: str
    dataset: str
    dataset_version: int
    app_version: str
    app_models: list[str]
    judge_model: str | None
    items: int
    means: dict[str, float]
    errors: dict[str, int]
    judge_calls: int = 0
    judge_cache_hits: int = 0
    judge_retry_wait_ms: float = 0.0
    rows: list[dict[str, Any]] = field(default_factory=list)


def parse_scorers(specs: list[str]) -> list[str]:
    for spec in specs:
        kind, _, name = spec.partition(":")
        if kind == "judge":
            if name not in RUBRICS:
                raise JudgeConfigError(f"unknown rubric {name!r}; known: {sorted(RUBRICS)}")
        elif spec not in CODE_SCORERS:
            raise ValueError(f"unknown scorer {spec!r}; known: {sorted(CODE_SCORERS)}")
    return specs


async def score_app_version(
    session: AsyncSession,
    *,
    project: str,
    dataset: str,
    app_version: str,
    scorers: list[str],
    judge: LLMJudge | None = None,
    match_key: str = "question_id",
    limit: int | None = None,
    concurrency: int = 4,
) -> ScoreReport:
    proj = await session.scalar(select(Project).where(Project.name == project))
    if proj is None:
        raise ValueError(f"no project {project!r}")
    ds = await session.scalar(
        select(Dataset).where(Dataset.project_id == proj.id, Dataset.name == dataset)
    )
    if ds is None:
        raise ValueError(f"no dataset {dataset!r} in project {project!r}")
    version = await latest_version(session, ds.id)
    if version is None:
        raise ValueError(f"dataset {dataset!r} has no items")
    items = list(
        await session.scalars(
            select(DatasetItem)
            .where(DatasetItem.dataset_version_id == version.id)
            .order_by(DatasetItem.position)
        )
    )
    traces = await session.scalars(
        select(Trace)
        .where(
            Trace.project_id == proj.id,
            Trace.metadata_["app_version"].astext == app_version,
            Trace.status == "ok",
        )
        .order_by(Trace.start_time.desc())
    )
    latest: dict[str, Trace] = {}
    for t in traces:
        key = (t.metadata_ or {}).get(match_key)
        if key is not None:
            latest.setdefault(str(key), t)
    pairs = [
        (item, latest[k])
        for item in items
        if (k := str((item.metadata_ or {}).get(match_key))) in latest
    ][: limit or None]
    app_models = sorted({str((t.metadata_ or {}).get("model")) for _, t in pairs})
    if judge is not None and any(s.startswith("judge:") for s in scorers):
        check_judge_family(judge.backend.model, set(app_models))

    values: dict[str, list[float]] = {s: [] for s in scorers}
    errors: dict[str, int] = dict.fromkeys(scorers, 0)
    report = ScoreReport(
        project=project,
        dataset=dataset,
        dataset_version=version.version,
        app_version=app_version,
        app_models=app_models,
        judge_model=judge.backend.model if judge else None,
        items=len(pairs),
        means={},
        errors=errors,
    )
    sem = asyncio.Semaphore(concurrency)
    done = 0

    async def score_one(item: DatasetItem, trace: Trace) -> dict[str, Any]:
        nonlocal done
        row: dict[str, Any] = {
            "item_key": str(item.item_key),
            "trace_id": str(trace.id),
            match_key: (item.metadata_ or {}).get(match_key),
            "output": trace.output,
            "expected": item.expected_output,
        }
        async with sem:
            for spec in scorers:
                kind, _, rubric_name = spec.partition(":")
                try:
                    if kind == "judge":
                        if judge is None:
                            raise JudgeConfigError("judge scorer requested without a judge")
                        res = await judge.score(
                            RUBRICS[rubric_name],
                            input=item.input,
                            output=trace.output,
                            expected=item.expected_output,
                        )
                        report.judge_retry_wait_ms += res.retry_wait_ms
                        row[spec] = res.score
                        row[f"{spec}.rationale"] = res.rationale
                        row[f"{spec}.cached"] = res.cached
                    else:
                        out, exp = trace.output, item.expected_output
                        row[spec] = run_code_scorer(spec, out, exp, {}).value
                except JudgeQuotaExhausted:
                    raise
                except JudgeError as exc:
                    errors[spec] += 1
                    row[f"{spec}.error"] = str(exc)
                    log.warning("scorer failed", extra={"scorer": spec, "item": row["item_key"]})
        done += 1
        if done % 10 == 0:
            log.info("scored items", extra={"done": done, "of": len(pairs)})
        return row

    # Item order is kept; the judge's rate limiter bounds requests/minute across workers.
    report.rows = list(await asyncio.gather(*(score_one(i, t) for i, t in pairs)))
    for row in report.rows:
        for spec in scorers:
            if spec in row:
                values[spec].append(row[spec])
    report.means = {s: round(statistics.fmean(v), 4) for s, v in values.items() if v}
    if judge is not None:
        report.judge_calls, report.judge_cache_hits = judge.misses, judge.hits
    return report
