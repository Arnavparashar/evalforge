"""In-process tests for the health endpoint's degraded path (no external services needed)."""

import httpx
import pytest

from evalforge_api import main


async def test_health_reports_503_when_a_dependency_is_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def down() -> bool:
        return False

    async def up(_redis: object) -> bool:
        return True

    monkeypatch.setattr(main, "_check_db", down)
    monkeypatch.setattr(main, "_check_redis", up)
    main.app.state.redis = None  # lifespan is not run by ASGITransport

    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/health")

    assert resp.status_code == 503
    assert resp.json() == {"status": "degraded", "checks": {"database": False, "redis": True}}
