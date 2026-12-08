"""write_batch is idempotent: re-delivery of the same IDs never duplicates rows."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import delete, func, select

from evalforge_api.auth import get_or_create_project
from evalforge_api.db import get_sessionmaker
from evalforge_api.ingestion import write_batch
from evalforge_api.models import Project, Span, Trace
from evalforge_api.schemas import IngestBatch


async def test_write_batch_is_idempotent() -> None:
    now = datetime.now(UTC).isoformat()
    tid = str(uuid.uuid4())
    batch = IngestBatch.model_validate(
        {
            "traces": [{"id": tid, "name": "t", "start_time": now}] * 2,  # dup inside one batch
            "spans": [
                {"id": str(uuid.uuid4()), "trace_id": tid, "name": "s", "start_time": now}
                for _ in range(3)
            ],
        }
    )
    sm = get_sessionmaker()
    async with sm() as session, session.begin():
        project = await get_or_create_project(session, f"test-{uuid.uuid4().hex[:12]}")
    try:
        async with sm() as session, session.begin():
            first = await write_batch(session, project.id, batch)
        async with sm() as session, session.begin():
            second = await write_batch(session, project.id, batch)
        assert (first.traces_inserted, first.spans_inserted) == (1, 3)
        assert (second.traces_inserted, second.spans_inserted) == (0, 0)
        async with sm() as session:
            n_traces = await session.scalar(
                select(func.count()).select_from(Trace).where(Trace.project_id == project.id)
            )
            n_spans = await session.scalar(
                select(func.count()).select_from(Span).where(Span.project_id == project.id)
            )
        assert (n_traces, n_spans) == (1, 3)
    finally:
        async with sm() as session, session.begin():
            await session.execute(delete(Project).where(Project.id == project.id))
