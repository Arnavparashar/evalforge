"""Persisting ingested batches. Called by the worker; idempotent by client-generated ID."""

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from evalforge_api.models import Span, Trace
from evalforge_api.schemas import IngestBatch

INGEST_JOB = "ingest_batch"


@dataclass(frozen=True)
class WriteResult:
    traces_inserted: int
    spans_inserted: int


def _common(o: Any, project_id: uuid.UUID) -> dict[str, Any]:
    return {
        "id": o.id,
        "project_id": project_id,
        "name": o.name,
        "input": o.input,
        "output": o.output,
        "metadata_": o.metadata,
        "start_time": o.start_time,
        "end_time": o.end_time,
        "status": o.status,
        "error": o.error,
    }


async def write_batch(
    session: AsyncSession, project_id: uuid.UUID, batch: IngestBatch
) -> WriteResult:
    """Insert traces and spans, skipping any ID that already exists (first write wins).

    Runs in the caller's transaction; the caller commits.
    """
    traces_inserted = spans_inserted = 0
    if batch.traces:
        stmt = (
            insert(Trace)
            .values([_common(t, project_id) for t in batch.traces])
            .on_conflict_do_nothing(index_elements=[Trace.id])
            .returning(Trace.id)
        )
        traces_inserted = len((await session.execute(stmt)).all())
    if batch.spans:
        rows = [
            {
                **_common(s, project_id),
                "trace_id": s.trace_id,
                "parent_span_id": s.parent_span_id,
                "kind": s.kind,
                "model": s.model,
                "prompt_tokens": s.prompt_tokens,
                "completion_tokens": s.completion_tokens,
                "cost_usd": s.cost_usd,
                "retry_wait_ms": s.retry_wait_ms,
            }
            for s in batch.spans
        ]
        stmt = (
            insert(Span)
            .values(rows)
            .on_conflict_do_nothing(index_elements=[Span.id])
            .returning(Span.id)
        )
        spans_inserted = len((await session.execute(stmt)).all())
    return WriteResult(traces_inserted, spans_inserted)
