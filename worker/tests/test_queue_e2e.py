"""End-to-end: a job enqueued on Redis is picked up by the running worker container."""

from arq import create_pool
from arq.connections import RedisSettings

from evalforge_api.settings import get_settings


async def test_running_worker_processes_a_job() -> None:
    redis = await create_pool(RedisSettings.from_dsn(get_settings().redis_url))
    try:
        job = await redis.enqueue_job("ping")
        assert job is not None
        assert await job.result(timeout=10) == "pong"
    finally:
        await redis.aclose()
