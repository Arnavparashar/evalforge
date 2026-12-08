"""Ingest endpoint against the running stack: auth, validation, async write, read-back."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from api_helpers import ProjectKey

from evalforge_api.auth import revoke_key
from evalforge_api.db import get_sessionmaker


def _batch(n_traces: int = 1) -> tuple[dict[str, Any], list[str]]:
    now = datetime.now(UTC)
    traces, spans, ids = [], [], []
    for i in range(n_traces):
        tid = str(uuid.uuid4())
        ids.append(tid)
        traces.append(
            {
                "id": tid,
                "name": f"t{i}",
                "input": {"q": "hi\u0000"},  # NUL must be stripped, not crash the worker
                "output": "ok",
                "start_time": (now + timedelta(seconds=i)).isoformat(),
                "end_time": (now + timedelta(seconds=i, milliseconds=250)).isoformat(),
            }
        )
        root = str(uuid.uuid4())
        spans += [
            {
                "id": root,
                "trace_id": tid,
                "name": "retrieve",
                "kind": "retrieval",
                "start_time": now.isoformat(),
                "end_time": (now + timedelta(milliseconds=50)).isoformat(),
            },
            {
                "id": str(uuid.uuid4()),
                "trace_id": tid,
                "parent_span_id": root,
                "name": "generate",
                "kind": "llm",
                "model": "m",
                "prompt_tokens": 100,
                "completion_tokens": 20,
                "cost_usd": 0.5,
                "start_time": now.isoformat(),
                "end_time": (now + timedelta(milliseconds=100)).isoformat(),
                "status": "error",
                "error": "Timeout: slow",
            },
        ]
    return {"traces": traces, "spans": spans}, ids


def _auth(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


async def _wait_for_trace(api: httpx.AsyncClient, trace_id: str) -> dict[str, Any]:
    for _ in range(100):
        resp = await api.get(f"/v1/traces/{trace_id}")
        if resp.status_code == 200 and len(resp.json()["spans"]) == 2:
            return resp.json()
        await asyncio.sleep(0.1)
    raise AssertionError(f"trace {trace_id} was not ingested")


async def test_ingest_requires_a_valid_key(api: httpx.AsyncClient, project_key: ProjectKey) -> None:
    body, _ = _batch()
    for headers in (
        {},
        {"Authorization": "Bearer ef_not-a-real-key"},
        {"Authorization": "Bearer not-even-prefixed"},
        {"Authorization": f"Basic {project_key.key}"},
    ):
        resp = await api.post("/v1/ingest", json=body, headers=headers)
        assert resp.status_code == 401, headers
        assert resp.headers["www-authenticate"] == "Bearer"


async def test_revoked_key_is_rejected(api: httpx.AsyncClient, project_key: ProjectKey) -> None:
    body, _ = _batch()
    assert (await api.post("/v1/ingest", json=body, headers=_auth(project_key.key))).is_success
    async with get_sessionmaker()() as session, session.begin():
        assert await revoke_key(session, project_key.key_id)
    resp = await api.post("/v1/ingest", json=body, headers=_auth(project_key.key))
    assert resp.status_code == 401


async def test_invalid_payloads_are_rejected(
    api: httpx.AsyncClient, project_key: ProjectKey
) -> None:
    good, _ = _batch()
    bad_cases = [
        {"traces": [], "spans": []},  # empty
        {"traces": [{**good["traces"][0], "id": "not-a-uuid"}]},
        {"traces": [{**good["traces"][0], "start_time": "2026-01-01T00:00:00"}]},  # naive time
        {"spans": [{**good["spans"][1], "prompt_tokens": -1}]},
        {"spans": [{**good["spans"][1], "kind": "banana"}]},
        {"traces": good["traces"], "unexpected": 1},
        {"traces": good["traces"] * 1001},  # over the batch limit
    ]
    for body in bad_cases:
        resp = await api.post("/v1/ingest", json=body, headers=_auth(project_key.key))
        assert resp.status_code == 422, body


async def test_ingest_is_written_and_readable(
    api: httpx.AsyncClient, project_key: ProjectKey
) -> None:
    body, ids = _batch(3)
    resp = await api.post("/v1/ingest", json=body, headers=_auth(project_key.key))
    assert resp.status_code == 202
    assert resp.json() == {"traces": 3, "spans": 6}

    detail = await _wait_for_trace(api, ids[0])
    assert detail["project_id"] == str(project_key.project_id)
    assert detail["input"] == {"q": "hi"}
    assert detail["latency_ms"] == 250
    assert (detail["span_count"], detail["total_tokens"], detail["cost_usd"]) == (2, 120, 0.5)
    by_name = {s["name"]: s for s in detail["spans"]}
    assert by_name["generate"]["parent_span_id"] == by_name["retrieve"]["id"]
    assert by_name["generate"]["status"] == "error"
    assert by_name["generate"]["latency_ms"] == 100

    for tid in ids[1:]:
        await _wait_for_trace(api, tid)
    page1 = (
        await api.get("/v1/traces", params={"project_id": str(project_key.project_id), "limit": 2})
    ).json()
    page2 = (
        await api.get(
            "/v1/traces",
            params={"project_id": str(project_key.project_id), "limit": 2, "page": 2},
        )
    ).json()
    assert page1["total"] == page2["total"] == 3
    assert [t["name"] for t in page1["items"] + page2["items"]] == ["t2", "t1", "t0"]  # newest 1st

    current = await api.get("/v1/projects/current", headers=_auth(project_key.key))
    assert current.json()["name"] == project_key.name


async def test_read_endpoints_validate_and_404(api: httpx.AsyncClient) -> None:
    assert (await api.get(f"/v1/traces/{uuid.uuid4()}")).status_code == 404
    assert (await api.get("/v1/traces", params={"limit": 101})).status_code == 422
    assert (await api.get("/v1/traces", params={"page": 0})).status_code == 422
    assert (await api.get("/v1/projects/current")).status_code == 401
    projects = (await api.get("/v1/projects", params={"limit": 1})).json()
    assert set(projects) == {"items", "page", "limit", "total"}
