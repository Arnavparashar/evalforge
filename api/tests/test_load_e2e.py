"""Phase 1 acceptance: 1,000 traces sent through the SDK, twice, land exactly once."""

import asyncio
import os
import subprocess
import sys
import uuid
from pathlib import Path

from api_helpers import API_URL, ProjectKey
from arq import create_pool
from arq.connections import RedisSettings
from sqlalchemy import func, select

from evalforge_api.db import get_sessionmaker
from evalforge_api.ingestion import INGEST_JOB
from evalforge_api.models import Span, Trace
from evalforge_api.settings import get_settings

SCRIPT = Path(__file__).resolve().parents[2] / "sdk" / "examples" / "load_traces.py"
N = 1000


async def _counts(project_id: uuid.UUID) -> tuple[int, int]:
    async with get_sessionmaker()() as session:
        traces = await session.scalar(
            select(func.count()).select_from(Trace).where(Trace.project_id == project_id)
        )
        spans = await session.scalar(
            select(func.count()).select_from(Span).where(Span.project_id == project_id)
        )
    return traces or 0, spans or 0


async def _wait_for_queue_idle(max_wait_s: float = 60) -> None:
    """Wait until no ingest job is queued or running. Other jobs (experiments, the reaper
    cron) may be busy on the same worker and are not this test's concern. arq keeps a job
    in its queue until it finishes, so the queue covers running jobs too."""
    redis = await create_pool(RedisSettings.from_dsn(get_settings().redis_url))
    try:
        for _ in range(int(max_wait_s / 0.1)):
            if not [j for j in await redis.queued_jobs() if j.function == INGEST_JOB]:
                return
            await asyncio.sleep(0.1)
        raise AssertionError("ingest queue did not drain")
    finally:
        await redis.aclose()


def _run_script(key: str, run_id: str) -> str:
    env = {**os.environ, "EVALFORGE_API_KEY": key, "EVALFORGE_BASE_URL": API_URL}
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--n", str(N), "--run-id", run_id],
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


async def test_sending_1000_traces_twice_stores_exactly_1000(project_key: ProjectKey) -> None:
    run_id = uuid.uuid4().hex
    out = await asyncio.to_thread(_run_script, project_key.key, run_id)
    assert f"now has {N} traces" in out
    await _wait_for_queue_idle()
    assert await _counts(project_key.project_id) == (N, 2 * N)

    out = await asyncio.to_thread(_run_script, project_key.key, run_id)  # identical IDs again
    assert f"now has {N} traces" in out
    await _wait_for_queue_idle()
    assert await _counts(project_key.project_id) == (N, 2 * N)
