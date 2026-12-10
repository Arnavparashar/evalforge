"""Read endpoints used by the web UI. Every list endpoint is paginated (page/limit/total)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from evalforge_api.auth import require_project
from evalforge_api.db import get_session
from evalforge_api.models import Project, Span, Trace
from evalforge_api.schemas import (
    Page,
    ProjectOut,
    SpanOut,
    TraceDetail,
    TraceSummary,
    latency_ms,
    model_latency_ms,
)

router = APIRouter(prefix="/v1", tags=["read"])

Session = Annotated[AsyncSession, Depends(get_session)]
PageNo = Annotated[int, Query(ge=1)]
Limit = Annotated[int, Query(ge=1, le=100)]


async def _total(session: AsyncSession, stmt: Select[tuple[object]]) -> int:
    return await session.scalar(select(func.count()).select_from(stmt.subquery())) or 0


@router.get("/projects", response_model=Page[ProjectOut])
async def list_projects(session: Session, page: PageNo = 1, limit: Limit = 50) -> Page[ProjectOut]:
    base = select(Project)
    rows = await session.scalars(
        base.order_by(Project.name).offset((page - 1) * limit).limit(limit)
    )
    return Page[ProjectOut](
        items=[ProjectOut.model_validate(p) for p in rows],
        page=page,
        limit=limit,
        total=await _total(session, base),
    )


@router.get("/projects/current", response_model=ProjectOut)
async def current_project(project: Annotated[Project, Depends(require_project)]) -> ProjectOut:
    """The project the presented API key belongs to (lets SDK users check their key)."""
    return ProjectOut.model_validate(project)


async def _span_rollups(
    session: AsyncSession, trace_ids: list[uuid.UUID]
) -> dict[uuid.UUID, tuple[int, int, float]]:
    if not trace_ids:
        return {}
    rows = await session.execute(
        select(
            Span.trace_id,
            func.count(),
            func.coalesce(
                func.sum(
                    func.coalesce(Span.prompt_tokens, 0) + func.coalesce(Span.completion_tokens, 0)
                ),
                0,
            ),
            func.coalesce(func.sum(Span.cost_usd), 0),
        )
        .where(Span.trace_id.in_(trace_ids))
        .group_by(Span.trace_id)
    )
    return {tid: (int(n), int(tokens), float(cost)) for tid, n, tokens, cost in rows}


def _summary(t: Trace, rollup: tuple[int, int, float] | None) -> TraceSummary:
    n, tokens, cost = rollup or (0, 0, 0.0)
    return TraceSummary(
        id=t.id,
        project_id=t.project_id,
        name=t.name,
        start_time=t.start_time,
        end_time=t.end_time,
        latency_ms=latency_ms(t.start_time, t.end_time),
        status=t.status,  # type: ignore[arg-type]
        error=t.error,
        span_count=n,
        total_tokens=tokens,
        cost_usd=cost,
    )


@router.get("/traces", response_model=Page[TraceSummary])
async def list_traces(
    session: Session,
    project_id: uuid.UUID | None = None,
    page: PageNo = 1,
    limit: Limit = 50,
) -> Page[TraceSummary]:
    base = select(Trace)
    if project_id is not None:
        base = base.where(Trace.project_id == project_id)
    traces = list(
        await session.scalars(
            base.order_by(Trace.start_time.desc(), Trace.id.desc())
            .offset((page - 1) * limit)
            .limit(limit)
        )
    )
    rollups = await _span_rollups(session, [t.id for t in traces])
    return Page[TraceSummary](
        items=[_summary(t, rollups.get(t.id)) for t in traces],
        page=page,
        limit=limit,
        total=await _total(session, base),
    )


@router.get("/traces/{trace_id}", response_model=TraceDetail)
async def get_trace(trace_id: uuid.UUID, session: Session) -> TraceDetail:
    trace = await session.get(Trace, trace_id)
    if trace is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "trace not found")
    # Scope spans to the trace's project so another project can't inject spans into it.
    spans = list(
        await session.scalars(
            select(Span)
            .where(Span.trace_id == trace_id, Span.project_id == trace.project_id)
            .order_by(Span.start_time, Span.id)
        )
    )
    tokens = sum((s.prompt_tokens or 0) + (s.completion_tokens or 0) for s in spans)
    cost = float(sum(s.cost_usd or 0 for s in spans))
    summary = _summary(trace, (len(spans), tokens, cost))
    return TraceDetail(
        **summary.model_dump(),
        input=trace.input,
        output=trace.output,
        metadata=trace.metadata_,
        spans=[
            SpanOut(
                id=s.id,
                trace_id=s.trace_id,
                parent_span_id=s.parent_span_id,
                name=s.name,
                kind=s.kind,
                input=s.input,
                output=s.output,
                metadata=s.metadata_,
                model=s.model,
                prompt_tokens=s.prompt_tokens,
                completion_tokens=s.completion_tokens,
                cost_usd=float(s.cost_usd) if s.cost_usd is not None else None,
                start_time=s.start_time,
                end_time=s.end_time,
                latency_ms=latency_ms(s.start_time, s.end_time),
                retry_wait_ms=s.retry_wait_ms,
                model_latency_ms=model_latency_ms(s.start_time, s.end_time, s.retry_wait_ms),
                status=s.status,  # type: ignore[arg-type]
                error=s.error,
            )
            for s in spans
        ],
    )
