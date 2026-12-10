"""Experiment endpoints: create (queues a worker job), list, detail, items, resume, compare.

Unauthenticated like the other UI endpoints (local single-user tool; see DECISIONS.md).
"""

import logging
import uuid
from dataclasses import asdict
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from evalforge_api.db import get_session
from evalforge_api.experiments import (
    Comparison,
    ExperimentError,
    ItemDiff,
    ItemFilter,
    Summary,
    compare,
    create_experiment,
    enqueue,
    filter_items,
    load_items,
    model_latency,
    summarize,
)
from evalforge_api.models import Dataset, DatasetItem, Experiment, ExperimentItem
from evalforge_api.routes.read import Limit, PageNo
from evalforge_api.schemas import Page

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1", tags=["experiments"])
Session = Annotated[AsyncSession, Depends(get_session)]

# Default aggregate regression threshold: a paired mean drop larger than this is flagged.
# Set above the run-to-run spread measured by running version A three times (DECISIONS.md).
DEFAULT_THRESHOLD = 0.05
DEFAULT_ITEM_THRESHOLD = 0.1


class ExperimentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: uuid.UUID
    dataset_version: Annotated[int, Field(ge=1)] | None = None
    name: Annotated[str, Field(min_length=1, max_length=200)]
    target: Annotated[str, Field(max_length=100)]
    target_config: dict[str, Any] = Field(default_factory=dict)
    scorers: list[str]
    concurrency: Annotated[int, Field(ge=1, le=32)] = 4


class ExperimentOut(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    dataset_id: uuid.UUID
    dataset_version_id: uuid.UUID
    name: str
    target: str
    target_config: dict[str, Any]
    scorers: list[str]
    concurrency: int
    status: str
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    summary: dict[str, Any]


class ItemOut(BaseModel):
    id: uuid.UUID
    item_key: uuid.UUID
    position: int
    status: str
    attempts: int
    input: Any = None
    expected_output: Any = None
    output: Any
    error: str | None
    scores: dict[str, float] | None
    score_details: dict[str, Any] | None
    model: str | None
    prompt_tokens: int | None
    completion_tokens: int | None
    cost_usd: float | None
    latency_ms: float | None
    retry_wait_ms: float | None
    model_latency_ms: float | None


class ItemDiffOut(BaseModel):
    item_key: uuid.UUID
    position: int
    input: Any
    expected_output: Any
    base: ItemOut | None
    candidate: ItemOut | None
    regressions: list[str]
    improvements: list[str]
    verdict_changed: list[str]


class CompareOut(BaseModel):
    base: ExperimentOut
    candidate: ExperimentOut
    threshold: float
    item_threshold: float
    scorers: list[dict[str, Any]]
    verdict_changes: dict[str, dict[str, int]]
    deltas: dict[str, float | None]
    regressed: bool
    items: Page[ItemDiffOut]


def _exp_out(e: Experiment, summary: Summary) -> ExperimentOut:
    return ExperimentOut(
        id=e.id,
        project_id=e.project_id,
        dataset_id=e.dataset_id,
        dataset_version_id=e.dataset_version_id,
        name=e.name,
        target=e.target,
        target_config=e.target_config,
        scorers=e.scorers,
        concurrency=e.concurrency,
        status=e.status,
        error=e.error,
        created_at=e.created_at,
        started_at=e.started_at,
        finished_at=e.finished_at,
        summary=asdict(summary),
    )


def _item_out(i: ExperimentItem, input: Any = None, expected: Any = None) -> ItemOut:
    return ItemOut(
        id=i.id,
        item_key=i.item_key,
        position=i.position,
        status=i.status,
        attempts=i.attempts,
        input=input,
        expected_output=expected,
        output=i.output,
        error=i.error,
        scores=i.scores,
        score_details=i.score_details,
        model=i.model,
        prompt_tokens=i.prompt_tokens,
        completion_tokens=i.completion_tokens,
        cost_usd=float(i.cost_usd) if i.cost_usd is not None else None,
        latency_ms=i.latency_ms,
        retry_wait_ms=i.retry_wait_ms,
        model_latency_ms=model_latency(i),
    )


async def _experiment(session: AsyncSession, experiment_id: uuid.UUID) -> Experiment:
    e = await session.get(Experiment, experiment_id)
    if e is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "experiment not found")
    return e


async def _inputs(session: AsyncSession, items: list[ExperimentItem]) -> dict[uuid.UUID, Any]:
    ids = [i.dataset_item_id for i in items]
    if not ids:
        return {}
    rows = await session.execute(
        select(DatasetItem.id, DatasetItem.input, DatasetItem.expected_output).where(
            DatasetItem.id.in_(ids)
        )
    )
    return {r[0]: (r[1], r[2]) for r in rows}


@router.post("/experiments", status_code=201, response_model=ExperimentOut)
async def create(body: ExperimentCreate, request: Request, session: Session) -> ExperimentOut:
    dataset = await session.get(Dataset, body.dataset_id)
    if dataset is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "dataset not found")
    try:
        exp = await create_experiment(
            session,
            dataset=dataset,
            name=body.name,
            target=body.target,
            target_config=body.target_config,
            scorers=body.scorers,
            concurrency=body.concurrency,
            dataset_version=body.dataset_version,
        )
    except ExperimentError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from None
    await session.commit()
    try:
        await enqueue(request.app.state.queue, exp.id)
    except Exception:
        # Not fatal: the worker's reaper picks up queued experiments within a minute.
        log.warning("enqueue failed; reaper will pick the experiment up", exc_info=True)
    await session.refresh(exp)
    return _exp_out(exp, summarize(exp.scorers, await load_items(session, exp.id)))


@router.get("/experiments", response_model=Page[ExperimentOut])
async def list_experiments(
    session: Session,
    project_id: uuid.UUID | None = None,
    dataset_id: uuid.UUID | None = None,
    page: PageNo = 1,
    limit: Limit = 50,
) -> Page[ExperimentOut]:
    base = select(Experiment)
    if project_id is not None:
        base = base.where(Experiment.project_id == project_id)
    if dataset_id is not None:
        base = base.where(Experiment.dataset_id == dataset_id)
    total = await session.scalar(select(func.count()).select_from(base.subquery())) or 0
    exps = list(
        await session.scalars(
            base.order_by(Experiment.created_at.desc(), Experiment.id)
            .offset((page - 1) * limit)
            .limit(limit)
        )
    )
    out = [_exp_out(e, summarize(e.scorers, await load_items(session, e.id))) for e in exps]
    return Page[ExperimentOut](items=out, page=page, limit=limit, total=total)


@router.get("/experiments/{experiment_id}", response_model=ExperimentOut)
async def get_experiment(experiment_id: uuid.UUID, session: Session) -> ExperimentOut:
    e = await _experiment(session, experiment_id)
    return _exp_out(e, summarize(e.scorers, await load_items(session, e.id)))


@router.get("/experiments/{experiment_id}/items", response_model=Page[ItemOut])
async def list_items(
    experiment_id: uuid.UUID,
    session: Session,
    status_: Annotated[str | None, Query(alias="status")] = None,
    page: PageNo = 1,
    limit: Limit = 50,
) -> Page[ItemOut]:
    await _experiment(session, experiment_id)
    base = select(ExperimentItem).where(ExperimentItem.experiment_id == experiment_id)
    if status_:
        base = base.where(ExperimentItem.status == status_)
    total = await session.scalar(select(func.count()).select_from(base.subquery())) or 0
    items = list(
        await session.scalars(
            base.order_by(ExperimentItem.position).offset((page - 1) * limit).limit(limit)
        )
    )
    inputs = await _inputs(session, items)
    out = [_item_out(i, *inputs.get(i.dataset_item_id, (None, None))) for i in items]
    return Page[ItemOut](items=out, page=page, limit=limit, total=total)


@router.post("/experiments/{experiment_id}/resume", response_model=ExperimentOut)
async def resume(experiment_id: uuid.UUID, request: Request, session: Session) -> ExperimentOut:
    """Re-queue a failed or interrupted experiment; errored items get a fresh set of attempts.
    Finished items are kept, and generated-but-unscored items are only re-scored."""
    e = await _experiment(session, experiment_id)
    if e.status == "completed" and not await session.scalar(
        select(func.count()).where(
            ExperimentItem.experiment_id == e.id, ExperimentItem.status == "error"
        )
    ):
        raise HTTPException(status.HTTP_409_CONFLICT, "experiment already completed")
    await session.execute(
        update(ExperimentItem)
        .where(ExperimentItem.experiment_id == e.id, ExperimentItem.status == "error")
        .values(status="pending", attempts=0, error=None)
    )
    e.status, e.error, e.finished_at = "queued", None, None
    await session.commit()
    await enqueue(request.app.state.queue, e.id)
    await session.refresh(e)
    return _exp_out(e, summarize(e.scorers, await load_items(session, e.id)))


def _deltas(c: Comparison) -> dict[str, float | None]:
    def d(a: float | None, b: float | None) -> float | None:
        return None if a is None or b is None else b - a

    b, k = c.base, c.candidate
    return {
        "cost_usd": d(b.total_cost_usd, k.total_cost_usd),
        "tokens": float(k.total_tokens - b.total_tokens),
        "mean_latency_ms": d(b.mean_latency_ms, k.mean_latency_ms),
        "mean_model_latency_ms": d(b.mean_model_latency_ms, k.mean_model_latency_ms),
        "p95_model_latency_ms": d(b.p95_model_latency_ms, k.p95_model_latency_ms),
        "mean_output_words": d(b.mean_output_words, k.mean_output_words),
    }


def _diff_out(d: ItemDiff, inputs: dict[uuid.UUID, Any]) -> ItemDiffOut:
    src = d.base or d.candidate
    inp, exp = inputs.get(src.dataset_item_id, (None, None)) if src else (None, None)
    return ItemDiffOut(
        item_key=d.item_key,
        position=d.position,
        input=inp,
        expected_output=exp,
        base=_item_out(d.base) if d.base else None,
        candidate=_item_out(d.candidate) if d.candidate else None,
        regressions=d.regressions,
        improvements=d.improvements,
        verdict_changed=d.verdict_changed,
    )


@router.get("/compare", response_model=CompareOut)
async def compare_experiments(
    session: Session,
    base: uuid.UUID,
    candidate: uuid.UUID,
    threshold: Annotated[float, Query(ge=0, le=1)] = DEFAULT_THRESHOLD,
    item_threshold: Annotated[float, Query(ge=0, le=1)] = DEFAULT_ITEM_THRESHOLD,
    only: ItemFilter = "all",
    page: PageNo = 1,
    limit: Limit = 50,
) -> CompareOut:
    """Two experiments side by side: per-scorer paired deltas (flagged when the drop exceeds
    `threshold`), judge verdict changes, cost/latency deltas, and per-item diffs."""
    b, c = await _experiment(session, base), await _experiment(session, candidate)
    b_items, c_items = await load_items(session, b.id), await load_items(session, c.id)
    try:
        cmp = compare(b, b_items, c, c_items, threshold=threshold, item_threshold=item_threshold)
    except ExperimentError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from None
    selected = filter_items(cmp.items, only)
    window = selected[(page - 1) * limit : page * limit]
    sources = [x for d in window for x in (d.base, d.candidate) if x]
    inputs = await _inputs(session, sources)
    return CompareOut(
        base=_exp_out(b, cmp.base),
        candidate=_exp_out(c, cmp.candidate),
        threshold=threshold,
        item_threshold=item_threshold,
        scorers=[asdict(s) for s in cmp.scorers],
        verdict_changes=cmp.verdict_changes,
        deltas=_deltas(cmp),
        regressed=any(s.flagged for s in cmp.scorers),
        items=Page[ItemDiffOut](
            items=[_diff_out(d, inputs) for d in window],
            page=page,
            limit=limit,
            total=len(selected),
        ),
    )
