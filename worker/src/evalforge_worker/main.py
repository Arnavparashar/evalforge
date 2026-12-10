"""arq worker entrypoint: `arq evalforge_worker.main.WorkerSettings`."""

import logging
import uuid
from typing import Any, ClassVar

from arq import Retry, cron, func
from arq.connections import RedisSettings
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError

from evalforge_api.db import get_engine, get_sessionmaker
from evalforge_api.experiments import EXPERIMENT_JOB
from evalforge_api.ingestion import INGEST_JOB, write_batch
from evalforge_api.log_config import configure_logging
from evalforge_api.schemas import IngestBatch
from evalforge_api.scoring.judge import CacheOnlyBackend, DbJudgeCache, JudgeClient, LLMJudge
from evalforge_api.settings import get_settings
from evalforge_worker.experiments import resume_stalled, run_experiment
from evalforge_worker.limits import ProviderLimits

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
    settings = get_settings()
    configure_logging(settings.log_level)
    # Shared by every job in this process, so rate limits hold across concurrent experiments.
    ctx["limits"] = ProviderLimits(settings.provider_rpm)
    # Without a key the judge still answers from the cache (recorded verdicts in CI).
    backend: JudgeClient | CacheOnlyBackend = CacheOnlyBackend(settings.judge_model)
    if settings.gemini_api_key is not None:
        backend = JudgeClient(
            settings.judge_base_url,
            settings.gemini_api_key.get_secret_value(),
            settings.judge_model,
            rpm=settings.judge_rpm,
        )
        ctx["judge_client"] = backend
    ctx["judge"] = LLMJudge(backend, DbJudgeCache(get_sessionmaker()))
    log.info(
        "worker started",
        extra={"judge_model": settings.judge_model, "judge_live": "judge_client" in ctx},
    )


async def shutdown(ctx: dict[str, Any]) -> None:
    if client := ctx.get("judge_client"):
        await client.aclose()
    await get_engine().dispose()


class WorkerSettings:
    functions: ClassVar[list[Any]] = [
        ping,
        ingest_batch,
        # Long-running; crash recovery is the lease + reaper, not arq retries.
        func(run_experiment, timeout=6 * 3600, max_tries=1),
    ]
    cron_jobs: ClassVar[list[Any]] = [cron(resume_stalled, second=0, run_at_startup=True)]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    max_tries = MAX_TRIES
    keep_result = 3600
    # `arq ... --check` (the container health check) reads this key.
    health_check_interval = 10


assert ingest_batch.__name__ == INGEST_JOB  # the API enqueues by this name
assert run_experiment.__name__ == EXPERIMENT_JOB
