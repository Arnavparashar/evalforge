"""Datasets over HTTP (live api): create, upload CSV/JSON/JSONL, versions, from-trace."""

import json
import uuid
from datetime import UTC, datetime

import httpx
from api_helpers import ProjectKey

from evalforge_api.db import get_sessionmaker
from evalforge_api.models import Trace


async def _create(api: httpx.AsyncClient, project_id: uuid.UUID, name: str = "qa") -> dict:
    r = await api.post("/v1/datasets", json={"project_id": str(project_id), "name": name})
    assert r.status_code == 201, r.text
    return r.json()


async def _items(api: httpx.AsyncClient, ds: str, **params: object) -> dict:
    r = await api.get(f"/v1/datasets/{ds}/items", params=params)
    assert r.status_code == 200, r.text
    return r.json()


async def test_create_list_and_duplicate_names(
    api: httpx.AsyncClient, project_key: ProjectKey
) -> None:
    ds = await _create(api, project_key.project_id)
    assert (ds["latest_version"], ds["item_count"]) == (None, 0)
    dup = await api.post(
        "/v1/datasets", json={"project_id": str(project_key.project_id), "name": "qa"}
    )
    assert dup.status_code == 409
    missing = await api.post("/v1/datasets", json={"project_id": str(uuid.uuid4()), "name": "x"})
    assert missing.status_code == 404
    page = (
        await api.get("/v1/datasets", params={"project_id": str(project_key.project_id)})
    ).json()
    assert page["total"] == 1 and page["items"][0]["id"] == ds["id"]


async def test_uploads_create_immutable_versions(
    api: httpx.AsyncClient, project_key: ProjectKey
) -> None:
    ds = (await _create(api, project_key.project_id))["id"]
    csv_body = (
        "input,expected_output,metadata,difficulty\n"
        'What is 2+2?,4,"{""topic"": ""math""}",easy\n'
        'Capital of France?,"[""Paris"", ""paris""]",,medium\n'
    )
    r = await api.post(f"/v1/datasets/{ds}/upload", params={"format": "csv"}, content=csv_body)
    assert r.status_code == 201, r.text
    assert (r.json()["version"], r.json()["item_count"]) == (1, 2)

    jsonl = "\n".join(json.dumps({"input": {"q": f"q{i}"}, "expected_output": i}) for i in range(3))
    r = await api.post(
        f"/v1/datasets/{ds}/upload",
        params={"format": "jsonl", "filename": "more.jsonl"},
        content=jsonl,
    )
    assert (r.json()["version"], r.json()["item_count"], r.json()["note"]) == (
        2,
        5,
        "upload more.jsonl",
    )

    v1 = await _items(api, ds, version=1)
    assert v1["total"] == 2
    first, second = v1["items"]
    assert first["input"] == "What is 2+2?" and first["expected_output"] == "4"
    assert first["metadata"] == {"topic": "math", "difficulty": "easy"}
    assert second["expected_output"] == ["Paris", "paris"]  # JSON cells are parsed

    latest = await _items(api, ds)
    assert latest["total"] == 5
    # Items carried into v2 keep their stable key.
    assert [i["item_key"] for i in latest["items"][:2]] == [first["item_key"], second["item_key"]]

    r = await api.post(
        f"/v1/datasets/{ds}/upload",
        params={"format": "json", "mode": "replace"},
        content=json.dumps([{"input": "only"}]),
    )
    assert r.json()["item_count"] == 1
    assert (await _items(api, ds, version=1))["total"] == 2  # old versions unchanged

    versions = (await api.get(f"/v1/datasets/{ds}/versions")).json()
    assert [v["version"] for v in versions["items"]] == [3, 2, 1]
    paged = await _items(api, ds, version=2, page=2, limit=2)
    assert [i["position"] for i in paged["items"]] == [2, 3]
    assert (await api.get(f"/v1/datasets/{ds}/items", params={"version": 9})).status_code == 404


async def test_bad_uploads_are_rejected_without_a_new_version(
    api: httpx.AsyncClient, project_key: ProjectKey
) -> None:
    ds = (await _create(api, project_key.project_id))["id"]
    cases = [
        ("csv", "question,answer\nx,y\n", "input"),
        ("json", '{"input": 1}', "array"),
        ("json", "[{}]", "item 1: input"),
        ("jsonl", '{"input": 1}\n{oops', "invalid JSON"),
        ("json", '[{"input": 1, "extra": 2}]', "extra"),
        ("csv", 'input,metadata\nx,"[1]"\n', "metadata"),
    ]
    for fmt, body, msg in cases:
        r = await api.post(f"/v1/datasets/{ds}/upload", params={"format": fmt}, content=body)
        assert r.status_code == 422, (fmt, body, r.text)
        assert msg in r.json()["detail"], r.json()
    assert (await api.get(f"/v1/datasets/{ds}")).json()["latest_version"] is None


async def test_add_item_from_trace_in_one_call(
    api: httpx.AsyncClient, project_key: ProjectKey
) -> None:
    ds = (await _create(api, project_key.project_id))["id"]
    trace_id = uuid.uuid4()
    async with get_sessionmaker()() as session, session.begin():
        session.add(
            Trace(
                id=trace_id,
                project_id=project_key.project_id,
                name="rag_qa",
                input={"question": "When was it built?"},
                output="1889",
                metadata_={"app_version": "A", "question_id": "q1"},
                start_time=datetime.now(UTC),
                status="ok",
            )
        )
    r = await api.post(f"/v1/datasets/{ds}/items/from-trace", json={"trace_id": str(trace_id)})
    assert r.status_code == 201, r.text
    item = (await _items(api, ds))["items"][0]
    assert item["input"] == {"question": "When was it built?"}
    assert item["expected_output"] == "1889"
    assert item["source_trace_id"] == str(trace_id)
    assert item["metadata"]["question_id"] == "q1" and item["metadata"]["source"] == "trace"

    unknown = await api.post(
        f"/v1/datasets/{ds}/items/from-trace", json={"trace_id": str(uuid.uuid4())}
    )
    assert unknown.status_code == 404
