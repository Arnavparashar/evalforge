"""arq worker entrypoint: `arq evalforge_worker.main.WorkerSettings`."""

import logging
import uuid
from typing import Any, ClassVar

from arq import Retry
from arq.connections import RedisSettings
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError

from evalforge_api.db import get_engine, get_sessionmaker
from evalforge_api.ingestion import INGEST_JOB, write_batch
from evalforge_api.log_config import configure_logging
from evalforge_api.schemas import IngestBatch
from evalforge_api.settings import get_settings

log = logging.getLogger(__name__)

MAX_TRIES = 8


async def ping(ctx: dict[str, Any]) -> str:
    """Trivial job used to prove the queue round trip works end to end."""
    return "pong"


async def ingest_batch(ctx: dict[str, Any], project_id: str, payload: dict[str, Any]) -> dict:
    """Write one validated ingest batch. Safe to run more than once for the same payload."""
    batch = IngestBatch.model_validate(payload)
    try:
        async with get_sessionmaker()() as session, session.begin():
            result = await write_batch(session, uuid.UUID(project_id), batch)
    except (DBAPIError, OSError) as exc:
        transient = isinstance(exc, OSError | OperationalError | InterfaceError) or getattr(
            exc, "connection_invalidated", False
        )
        if not transient:
            raise  # a data error won't fix itself; let the job fail and be logged
        # Transient database trouble: retry with exponential backoff. Writes are idempotent.
        delay = min(2 ** ctx["job_try"], 60)
        log.warning(
            "ingest write failed; retrying",
            extra={"project_id": project_id, "try": ctx["job_try"], "delay_s": delay},
        )
        raise Retry(defer=delay) from exc
    log.info(
        "ingest batch written",
        extra={
            "project_id": project_id,
            "traces": len(batch.traces),
            "traces_inserted": result.traces_inserted,
            "spans": len(batch.spans),
            "spans_inserted": result.spans_inserted,
        },
    )
    return {"traces_inserted": result.traces_inserted, "spans_inserted": result.spans_inserted}


async def startup(ctx: dict[str, Any]) -> None:
    configure_logging(get_settings().log_level)
    log.info("worker started")


async def shutdown(ctx: dict[str, Any]) -> None:
    await get_engine().dispose()


class WorkerSettings:
    functions: ClassVar[list[Any]] = [ping, ingest_batch]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    max_tries = MAX_TRIES
    keep_result = 3600
    # `arq ... --check` (the container health check) reads this key.
    health_check_interval = 10


assert ingest_batch.__name__ == INGEST_JOB  # the API enqueues by this name
