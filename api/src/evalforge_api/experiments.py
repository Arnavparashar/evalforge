"""Experiments: create, summarise and compare. The worker (`evalforge_worker.experiments`)
runs them; see the Experiment model for the lifecycle."""

import statistics
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from arq import ArqRedis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from evalforge_api.datasets import latest_version
from evalforge_api.models import (
    Dataset,
    DatasetItem,
    DatasetVersion,
    Experiment,
    ExperimentItem,
)
from evalforge_api.scoring.code import CODE_SCORERS, as_text
from evalforge_api.scoring.judge import RUBRICS

EXPERIMENT_JOB = "run_experiment"
KNOWN_TARGETS = ("sample_app", "echo")  # implemented in evalforge_worker.targets
ACTIVE = ("queued", "running")


class ExperimentError(ValueError):
    pass


def validate_scorers(scorers: list[str]) -> list[str]:
    if not scorers:
        raise ExperimentError("at least one scorer is required")
    for s in scorers:
        kind, _, name = s.partition(":")
        if kind == "judge" and name in RUBRICS:
            continue
        if s not in CODE_SCORERS:
            raise ExperimentError(
                f"unknown scorer {s!r}; code scorers: {sorted(CODE_SCORERS)}, "
                f"judge rubrics: {[f'judge:{r}' for r in sorted(RUBRICS)]}"
            )
    if len(set(scorers)) != len(scorers):
        raise ExperimentError("duplicate scorer")
    return scorers


async def create_experiment(
    session: AsyncSession,
    *,
    dataset: Dataset,
    name: str,
    target: str,
    target_config: dict[str, Any],
    scorers: list[str],
    concurrency: int = 4,
    dataset_version: int | None = None,
) -> Experiment:
    """Create the experiment and one pending row per dataset item. Caller commits/enqueues."""
    if target not in KNOWN_TARGETS:
        raise ExperimentError(f"unknown target {target!r}; known: {list(KNOWN_TARGETS)}")
    validate_scorers(scorers)
    if dataset_version is None:
        version = await latest_version(session, dataset.id)
    else:
        version = await session.scalar(
            select(DatasetVersion).where(
                DatasetVersion.dataset_id == dataset.id,
                DatasetVersion.version == dataset_version,
            )
        )
    if version is None:
        raise ExperimentError("dataset version not found (or the dataset has no items)")
    exp = Experiment(
        id=uuid.uuid4(),
        project_id=dataset.project_id,
        dataset_id=dataset.id,
        dataset_version_id=version.id,
        name=name,
        target=target,
        target_config=target_config,
        scorers=scorers,
        concurrency=concurrency,
        status="queued",
    )
    session.add(exp)
    await session.flush()
    items = await session.execute(
        select(DatasetItem.id, DatasetItem.item_key, DatasetItem.position).where(
            DatasetItem.dataset_version_id == version.id
        )
    )
    rows = [
        {
            "id": uuid.uuid4(),
            "experiment_id": exp.id,
            "dataset_item_id": item_id,
            "item_key": key,
            "position": pos,
            "status": "pending",
            "attempts": 0,
        }
        for item_id, key, pos in items
    ]
    for start in range(0, len(rows), 1000):
        await session.execute(ExperimentItem.__table__.insert(), rows[start : start + 1000])
    return exp


async def enqueue(queue: ArqRedis, experiment_id: uuid.UUID) -> None:
    await queue.enqueue_job(EXPERIMENT_JOB, str(experiment_id))


# ---- summaries -----------------------------------------------------------------------------


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, round(q * (len(s) - 1)))]


def _mean(values: list[float]) -> float | None:
    return statistics.fmean(values) if values else None


def words(output: Any) -> int:
    return len(as_text(output).split())


def model_latency(i: ExperimentItem) -> float | None:
    if i.latency_ms is None:
        return None
    return max(0.0, i.latency_ms - (i.retry_wait_ms or 0.0))


@dataclass
class Summary:
    counts: dict[str, int]
    scores: dict[str, dict[str, float | int | None]]
    total_cost_usd: float | None
    total_tokens: int
    mean_latency_ms: float | None
    p50_latency_ms: float | None
    p95_latency_ms: float | None
    mean_model_latency_ms: float | None
    p50_model_latency_ms: float | None
    p95_model_latency_ms: float | None
    total_retry_wait_ms: float
    mean_output_words: float | None


def summarize(scorers: list[str], items: list[ExperimentItem]) -> Summary:
    counts = dict.fromkeys(("pending", "generated", "done", "error"), 0)
    for i in items:
        counts[i.status] = counts.get(i.status, 0) + 1
    counts["total"] = len(items)
    done = [i for i in items if i.status == "done"]
    scores: dict[str, dict[str, float | int | None]] = {}
    for s in scorers:
        vals = [i.scores[s] for i in done if i.scores and s in i.scores]
        scores[s] = {"mean": _mean(vals), "n": len(vals)}
    lat = [i.latency_ms for i in done if i.latency_ms is not None]
    mlat = [m for i in done if (m := model_latency(i)) is not None]
    costs = [float(i.cost_usd) for i in done if i.cost_usd is not None]
    return Summary(
        counts=counts,
        scores=scores,
        # Unknown if any done item has no price (e.g. a model without a published price).
        total_cost_usd=sum(costs) if done and len(costs) == len(done) else None,
        total_tokens=sum((i.prompt_tokens or 0) + (i.completion_tokens or 0) for i in done),
        mean_latency_ms=_mean(lat),
        p50_latency_ms=_pct(lat, 0.5),
        p95_latency_ms=_pct(lat, 0.95),
        mean_model_latency_ms=_mean(mlat),
        p50_model_latency_ms=_pct(mlat, 0.5),
        p95_model_latency_ms=_pct(mlat, 0.95),
        total_retry_wait_ms=sum(i.retry_wait_ms or 0.0 for i in done),
        mean_output_words=_mean([words(i.output) for i in done]),
    )


async def load_items(session: AsyncSession, experiment_id: uuid.UUID) -> list[ExperimentItem]:
    return list(
        await session.scalars(
            select(ExperimentItem)
            .where(ExperimentItem.experiment_id == experiment_id)
            .order_by(ExperimentItem.position)
        )
    )


# ---- comparison ----------------------------------------------------------------------------

ItemFilter = Literal["all", "regressions", "changed", "verdict_changed"]


@dataclass
class ScorerDelta:
    scorer: str
    n: int
    base_mean: float | None
    candidate_mean: float | None
    delta: float | None
    regressed_items: int
    improved_items: int
    flagged: bool  # aggregate drop larger than the threshold


@dataclass
class ItemDiff:
    item_key: uuid.UUID
    position: int
    base: ExperimentItem | None
    candidate: ExperimentItem | None
    regressions: list[str] = field(default_factory=list)
    improvements: list[str] = field(default_factory=list)
    verdict_changed: list[str] = field(default_factory=list)


@dataclass
class Comparison:
    scorers: list[ScorerDelta]
    verdict_changes: dict[str, dict[str, int]]  # judge scorer -> {"pass_to_fail", "fail_to_pass"}
    base: Summary
    candidate: Summary
    items: list[ItemDiff]
    threshold: float
    item_threshold: float


def compare(
    base_exp: Experiment,
    base_items: list[ExperimentItem],
    cand_exp: Experiment,
    cand_items: list[ExperimentItem],
    *,
    threshold: float,
    item_threshold: float,
) -> Comparison:
    """Pair items by `item_key` (stable across dataset versions) and diff their scores.

    An item regresses on a scorer when the candidate's score is lower by more than
    `item_threshold`; a scorer is flagged when its paired mean drops by more than `threshold`.
    """
    if base_exp.dataset_id != cand_exp.dataset_id:
        raise ExperimentError("experiments must use the same dataset to be compared")
    scorers = [s for s in base_exp.scorers if s in cand_exp.scorers]
    b = {i.item_key: i for i in base_items}
    c = {i.item_key: i for i in cand_items}
    keys = sorted(b.keys() | c.keys(), key=lambda k: (b.get(k) or c[k]).position)
    diffs: list[ItemDiff] = []
    paired: dict[str, list[tuple[float, float]]] = {s: [] for s in scorers}
    verdicts = {
        s: {"pass_to_fail": 0, "fail_to_pass": 0} for s in scorers if s.startswith("judge:")
    }
    for k in keys:
        bi, ci = b.get(k), c.get(k)
        d = ItemDiff(k, (bi or ci).position, bi, ci)  # type: ignore[union-attr]
        bs = (bi.scores or {}) if bi and bi.status == "done" else {}
        cs = (ci.scores or {}) if ci and ci.status == "done" else {}
        for s in scorers:
            if s not in bs or s not in cs:
                continue
            paired[s].append((bs[s], cs[s]))
            if cs[s] < bs[s] - item_threshold:
                d.regressions.append(s)
            elif cs[s] > bs[s] + item_threshold:
                d.improvements.append(s)
            if s in verdicts and cs[s] != bs[s]:
                d.verdict_changed.append(s)
                verdicts[s]["pass_to_fail" if cs[s] < bs[s] else "fail_to_pass"] += 1
        diffs.append(d)
    deltas = []
    for s in scorers:
        pairs = paired[s]
        bm = _mean([p[0] for p in pairs])
        cm = _mean([p[1] for p in pairs])
        delta = None if bm is None or cm is None else cm - bm
        deltas.append(
            ScorerDelta(
                scorer=s,
                n=len(pairs),
                base_mean=bm,
                candidate_mean=cm,
                delta=delta,
                regressed_items=sum(1 for x, y in pairs if y < x - item_threshold),
                improved_items=sum(1 for x, y in pairs if y > x + item_threshold),
                # Tolerance: 57/60 - 1 is -0.050000000000000044, which is not a drop *larger*
                # than 0.05.
                flagged=delta is not None and delta < -threshold - 1e-9,
            )
        )
    return Comparison(
        scorers=deltas,
        verdict_changes=verdicts,
        base=summarize(base_exp.scorers, base_items),
        candidate=summarize(cand_exp.scorers, cand_items),
        items=diffs,
        threshold=threshold,
        item_threshold=item_threshold,
    )


def filter_items(items: list[ItemDiff], only: ItemFilter) -> list[ItemDiff]:
    if only == "regressions":
        return [d for d in items if d.regressions]
    if only == "changed":
        return [d for d in items if d.regressions or d.improvements or d.verdict_changed]
    if only == "verdict_changed":
        return [d for d in items if d.verdict_changed]
    return items
