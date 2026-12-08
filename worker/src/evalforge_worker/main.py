"""arq worker entrypoint: `arq evalforge_worker.main.WorkerSettings`."""

import logging
from typing import Any, ClassVar

from arq.connections import RedisSettings

from evalforge_api.log_config import configure_logging
from evalforge_api.settings import get_settings

log = logging.getLogger(__name__)


async def ping(ctx: dict[str, Any]) -> str:
    """Trivial job used to prove the queue round trip works end to end."""
    return "pong"


async def startup(ctx: dict[str, Any]) -> None:
    configure_logging(get_settings().log_level)
    log.info("worker started")


class WorkerSettings:
    functions: ClassVar[list[Any]] = [ping]
    on_startup = startup
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    # `arq ... --check` (the container health check) reads this key.
    health_check_interval = 10
