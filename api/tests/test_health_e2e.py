"""End-to-end: the running API container reports healthy Postgres and Redis, and is migrated."""

import os

import httpx
from sqlalchemy import text

from evalforge_api.db import get_engine

API_URL = os.environ.get("API_URL", "http://api:8000")


async def test_running_api_is_healthy() -> None:
    async with httpx.AsyncClient(base_url=API_URL, timeout=5) as client:
        resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "checks": {"database": True, "redis": True}}


async def test_database_is_at_migration_head() -> None:
    async with get_engine().connect() as conn:
        version = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
    assert version == "0001"
