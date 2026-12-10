"""Running experiments in the worker.

Crash safety: every item's progress is committed as it happens (pending -> generated ->
done | error), and a job only works on an experiment while it holds a lease that a heartbeat
renews. If the worker dies, the lease expires and `resume_stalled` (an arq cron job, also
run at startup) re-enqueues the experiment; the new job skips finished items, and items
whose output was already generated are only re-scored, not re-generated.
"""

import asyncio
import logging
import os
import random
import socket
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from evalforge_api.db import get_sessionmaker
from evalforge_api.experiments import EXPERIMENT_JOB
from evalforge_api.models import DatasetItem, Experiment, ExperimentItem
from evalforge_api.scoring.code import ScorerConfigError, run_code_scorer
from evalforge_api.scoring.judge import (
    RUBRICS,
    JudgeError,
    JudgeQuotaExhausted,
    LLMJudge,
    check_judge_family,
)
from evalforge_worker.limits import ProviderLimits
from evalforge_worker.targets import Target, TargetError, TargetResult, build_target

log = logging.getLogger(__name__)

LEASE_S = 60
HEARTBEAT_S = 15
MAX_ITEM_ATTEMPTS = 3
STALE_QUEUED_S = 30


@dataclass
class Lease:
    experiment_id: uuid.UUID
    owner: str
    lost: bool = False


async def acquire_lease(experiment_id: uuid.UUID, owner: str) -> bool:
    async with get_sessionmaker()() as session, session.begin():
        row = await session.execute(
            text(
                """
                UPDATE experiments
                SET lease_owner = :owner,
                    lease_until = now() + make_interval(secs => :lease),
                    status = 'running',
                    started_at = coalesce(started_at, now()),
                    error = NULL
                WHERE id = :id
                  AND status IN ('queued', 'running')
                  AND (lease_until IS NULL OR lease_until < now())
                RETURNING id
                """
            ),
            {"owner": owner, "lease": LEASE_S, "id": experiment_id},
        )
        return row.first() is not None


async def _heartbeat(lease: Lease) -> None:
    while True:
        await asyncio.sleep(HEARTBEAT_S)
        async with get_sessionmaker()() as session, session.begin():
            res = await session.execute(
                update(Experiment)
                .where(Experiment.id == lease.experiment_id, Experiment.lease_owner == lease.owner)
                .values(lease_until=datetime.now(UTC) + timedelta(seconds=LEASE_S))
            )
        if res.rowcount == 0:  # type: ignore[attr-defined]
            log.warning("experiment lease lost", extra={"experiment_id": str(lease.experiment_id)})
            lease.lost = True
            return


async def _release(lease: Lease, **values: Any) -> None:
    async with get_sessionmaker()() as session, session.begin():
        await session.execute(
            update(Experiment)
            .where(Experiment.id == lease.experiment_id, Experiment.lease_owner == lease.owner)
            .values(lease_owner=None, lease_until=None, **values)
        )


async def _save(item_id: uuid.UUID, **values: Any) -> None:
    async with get_sessionmaker()() as session, session.begin():
        await session.execute(
            update(ExperimentItem).where(ExperimentItem.id == item_id).values(**values)
        )


def _timed_run(target: Target, input: Any) -> tuple[TargetResult, float]:
    """Time the call inside the worker thread: waiting for a free thread is not latency."""
    t0 = time.monotonic()
    res = target.run(input)
    return res, (time.monotonic() - t0) * 1000


async def _generate(
    pool: ThreadPoolExecutor, target: Target, item: ExperimentItem, input: Any
) -> bool:
    """Run the target with retries (exponential backoff). Returns False if the item failed."""
    attempts = item.attempts
    while True:
        attempts += 1
        await _save(item.id, attempts=attempts)
        try:
            loop = asyncio.get_running_loop()
            res, latency_ms = await loop.run_in_executor(pool, _timed_run, target, input)
        except Exception as exc:
            if attempts >= MAX_ITEM_ATTEMPTS or isinstance(exc, TargetError):
                await _save(item.id, status="error", error=str(exc)[:2000])
                log.warning("item failed", extra={"item_id": str(item.id), "error": str(exc)})
                return False
            await asyncio.sleep(min(30.0, 2.0**attempts) * random.uniform(0.5, 1.0))
            continue
        item.output = res.output
        await _save(
            item.id,
            status="generated",
            output=res.output,
            error=None,
            model=res.model,
            prompt_tokens=res.prompt_tokens,
            completion_tokens=res.completion_tokens,
            cost_usd=res.cost_usd,
            latency_ms=latency_ms,
            retry_wait_ms=res.retry_wait_ms,
        )
        return True


async def _score(
    scorers: list[str], judge: LLMJudge | None, item: ExperimentItem, data: DatasetItem
) -> tuple[dict[str, float], dict[str, Any]]:
    scores: dict[str, float] = {}
    details: dict[str, Any] = {}
    for spec in scorers:
        kind, _, rubric = spec.partition(":")
        try:
            if kind == "judge":
                if judge is None:
                    raise JudgeError("no judge configured (GEMINI_API_KEY unset)")
                res = await judge.score(
                    RUBRICS[rubric],
                    input=data.input,
                    output=item.output,
                    expected=data.expected_output,
                )
                scores[spec] = res.score
                details[spec] = {"rationale": res.rationale, "cached": res.cached}
            else:
                s = run_code_scorer(spec, item.output, data.expected_output, {})
                scores[spec] = s.value
                if s.rationale:
                    details[spec] = {"rationale": s.rationale}
        except JudgeQuotaExhausted:
            raise
        except (JudgeError, ScorerConfigError) as exc:
            details[spec] = {"error": str(exc)[:500]}
    return scores, details


async def _pending(
    session: AsyncSession, exp_id: uuid.UUID
) -> list[tuple[ExperimentItem, DatasetItem]]:
    rows = await session.execute(
        select(ExperimentItem, DatasetItem)
        .join(DatasetItem, DatasetItem.id == ExperimentItem.dataset_item_id)
        .where(
            ExperimentItem.experiment_id == exp_id,
            ExperimentItem.status.in_(("pending", "generated")),
        )
        .order_by(ExperimentItem.position)
    )
    return [(i, d) for i, d in rows.tuples()]


async def run_experiment(ctx: dict[str, Any], experiment_id: str) -> dict[str, Any]:
    exp_id = uuid.UUID(experiment_id)
    owner = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
    if not await acquire_lease(exp_id, owner):
        log.info("experiment not runnable or held by another job", extra={"id": experiment_id})
        return {"status": "skipped"}
    lease = Lease(exp_id, owner)
    heartbeat = asyncio.create_task(_heartbeat(lease))
    final: dict[str, Any] = {}
    pool: ThreadPoolExecutor | None = None
    try:
        async with get_sessionmaker()() as session:
            exp = await session.get(Experiment, exp_id)
            assert exp is not None
            todo = await _pending(session, exp_id)
        judge: LLMJudge | None = ctx.get("judge")
        limits: ProviderLimits = ctx.get("limits") or ProviderLimits({})
        # A pool per experiment, sized to its concurrency: a target stuck in long rate-limit
        # sleeps can't starve other experiments of threads.
        pool = ThreadPoolExecutor(exp.concurrency, thread_name_prefix=f"exp-{experiment_id[:8]}")
        target = await asyncio.get_running_loop().run_in_executor(
            pool, build_target, exp.target, exp.target_config, limits
        )
        if judge is not None and any(s.startswith("judge:") for s in exp.scorers):
            check_judge_family(judge.backend.model, target.models)
        log.info("experiment started", extra={"id": experiment_id, "items": len(todo)})
        sem = asyncio.Semaphore(exp.concurrency)

        async def process(item: ExperimentItem, data: DatasetItem) -> None:
            async with sem:
                if lease.lost:
                    return
                if item.status == "pending" and not await _generate(pool, target, item, data.input):
                    return
                scores, details = await _score(exp.scorers, judge, item, data)
                await _save(
                    item.id,
                    status="done",
                    scores=scores,
                    score_details=details,
                    finished_at=datetime.now(UTC),
                )

        try:
            async with asyncio.TaskGroup() as tg:
                for item, data in todo:
                    tg.create_task(process(item, data))
        except ExceptionGroup as eg:
            quota = [e for e in eg.exceptions if isinstance(e, JudgeQuotaExhausted)]
            raise (quota or list(eg.exceptions))[0] from eg
        if lease.lost:
            return {"status": "lease_lost"}
        final = {"status": "completed", "finished_at": datetime.now(UTC)}
        log.info("experiment completed", extra={"id": experiment_id})
        return {"status": "completed", "items": len(todo)}
    except JudgeQuotaExhausted as exc:
        # Resumable: generated outputs are kept, so a resume after the reset only re-scores.
        final = {"status": "failed", "error": str(exc)}
        log.error("experiment stopped: judge quota", extra={"id": experiment_id})
        return {"status": "failed"}
    except Exception as exc:
        final = {"status": "failed", "error": f"{type(exc).__name__}: {exc}"[:2000]}
        log.exception("experiment failed", extra={"id": experiment_id})
        return {"status": "failed"}
    finally:
        heartbeat.cancel()
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
        # Releasing the lease on any exit (including cancellation at shutdown) lets the reaper
        # resume immediately; after a hard crash it resumes once the lease expires instead.
        await asyncio.shield(_release(lease, **final))


async def resume_stalled(ctx: dict[str, Any]) -> int:
    """Re-enqueue active experiments that nobody holds (crashed or never picked up)."""
    async with get_sessionmaker()() as session:
        rows = await session.scalars(
            select(Experiment.id).where(
                Experiment.status.in_(("queued", "running")),
                (Experiment.lease_until.is_(None)) | (Experiment.lease_until < datetime.now(UTC)),
                Experiment.created_at < datetime.now(UTC) - timedelta(seconds=STALE_QUEUED_S),
            )
        )
        ids = list(rows)
    for exp_id in ids:
        await ctx["redis"].enqueue_job(EXPERIMENT_JOB, str(exp_id))
        log.info("re-enqueued stalled experiment", extra={"id": str(exp_id)})
    return len(ids)
