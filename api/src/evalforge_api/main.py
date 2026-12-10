import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal

from arq import ArqRedis, create_pool
from arq.connections import RedisSettings
from fastapi import FastAPI, Response, status
from pydantic import BaseModel
from sqlalchemy import text

from evalforge_api.db import get_engine
from evalforge_api.log_config import configure_logging
from evalforge_api.routes import datasets, experiments, ingest, read
from evalforge_api.settings import get_settings

log = logging.getLogger(__name__)


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    checks: dict[str, bool]


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(settings.log_level)
    # arq's pool is a redis client too: used for enqueueing and for the health check.
    app.state.queue = await create_pool(RedisSettings.from_dsn(settings.redis_url))
    log.info("api started", extra={"environment": settings.environment})
    yield
    await app.state.queue.aclose()
    await get_engine().dispose()


app = FastAPI(title="Evalforge API", version="0.1.0", lifespan=lifespan)
app.include_router(ingest.router)
app.include_router(read.router)
app.include_router(datasets.router)
app.include_router(experiments.router)


async def _check_db() -> bool:
    try:
        async with get_engine().connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        log.exception("health check: database unreachable")
        return False


async def _check_redis(redis: ArqRedis) -> bool:
    try:
        return bool(await redis.ping())
    except Exception:
        log.exception("health check: redis unreachable")
        return False


@app.get("/health", response_model=HealthResponse)
async def health(response: Response) -> HealthResponse:
    checks = {"database": await _check_db(), "redis": await _check_redis(app.state.queue)}
    ok = all(checks.values())
    if not ok:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return HealthResponse(status="ok" if ok else "degraded", checks=checks)
