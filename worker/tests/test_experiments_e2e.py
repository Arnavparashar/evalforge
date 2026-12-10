"""Phase 4 e2e: experiments run in the worker, with retries, re-scoring and crash resume.

The `echo` target stands in for an LLM app (deterministic, no provider needed in CI).
"""

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from arq import create_pool
from arq.connections import RedisSettings
from sqlalchemy import delete, select, update

from evalforge_api.auth import get_or_create_project
from evalforge_api.datasets import ItemIn, add_version
from evalforge_api.db import get_sessionmaker
from evalforge_api.experiments import create_experiment, load_items
from evalforge_api.models import Dataset, Experiment, ExperimentItem, Project
from evalforge_api.settings import get_settings
from evalforge_worker.experiments import acquire_lease, resume_stalled, run_experiment

API_URL = "http://api:8000"
GOLD = {f"q{i}": f"answer {i}" for i in range(8)}


@pytest.fixture
async def dataset() -> AsyncIterator[Dataset]:
    sm = get_sessionmaker()
    async with sm() as session, session.begin():
        project = await get_or_create_project(session, f"test-exp-{uuid.uuid4().hex[:8]}")
        ds = Dataset(project_id=project.id, name="qa")
        session.add(ds)
        await session.flush()
        items = [ItemIn(input={"question": q}, expected_output=[a]) for q, a in GOLD.items()]
        await add_version(session, ds, items)
    yield ds
    async with sm() as session, session.begin():
        await session.execute(delete(Project).where(Project.id == ds.project_id))


async def _create(ds: Dataset, config: dict[str, Any], name: str = "e") -> uuid.UUID:
    async with get_sessionmaker()() as session, session.begin():
        exp = await create_experiment(
            session,
            dataset=ds,
            name=name,
            target="echo",
            target_config=config,
            scorers=["exact_match", "f1"],
            concurrency=3,
        )
    return exp.id


async def _wait_done(api: httpx.AsyncClient, exp_id: str, timeout_s: float = 60) -> dict:
    for _ in range(int(timeout_s / 0.25)):
        body = (await api.get(f"/v1/experiments/{exp_id}")).json()
        if body["status"] in ("completed", "failed"):
            return body
        await asyncio.sleep(0.25)
    raise AssertionError(f"experiment did not finish: {body['status']} {body['summary']}")


async def test_api_experiments_run_in_worker_and_compare(dataset: Dataset) -> None:
    wrong = {"q1": "nope", "q2": "answer 2 plus extra words"}
    async with httpx.AsyncClient(base_url=API_URL, timeout=10) as api:
        ids = []
        for name, answers in (("good", GOLD), ("bad", GOLD | wrong)):
            r = await api.post(
                "/v1/experiments",
                json={
                    "dataset_id": str(dataset.id),
                    "name": name,
                    "target": "echo",
                    "target_config": {"answers": answers},
                    "scorers": ["exact_match", "f1"],
                },
            )
            assert r.status_code == 201, r.text
            assert r.json()["summary"]["counts"]["pending"] == len(GOLD)
            ids.append(r.json()["id"])
        good, bad = [await _wait_done(api, i) for i in ids]
        assert good["status"] == "completed", good["error"]
        assert good["summary"]["scores"]["exact_match"] == {"mean": 1.0, "n": 8}
        assert bad["summary"]["scores"]["exact_match"]["mean"] == 6 / 8

        items = (await api.get(f"/v1/experiments/{ids[1]}/items", params={"limit": 3})).json()
        assert items["total"] == 8 and len(items["items"]) == 3
        assert items["items"][0]["input"] == {"question": "q0"}
        assert items["items"][1]["output"] == "nope"

        cmp = (await api.get("/v1/compare", params={"base": ids[0], "candidate": ids[1]})).json()
        assert cmp["regressed"] is True
        em = next(s for s in cmp["scorers"] if s["scorer"] == "exact_match")
        assert (em["delta"], em["regressed_items"], em["flagged"]) == (-0.25, 2, True)
        assert cmp["deltas"]["mean_output_words"] == pytest.approx((1 - 2 + 3) / 8)
        regs = (
            await api.get(
                "/v1/compare",
                params={"base": ids[0], "candidate": ids[1], "only": "regressions"},
            )
        ).json()["items"]
        assert regs["total"] == 2
        assert [d["candidate"]["output"] for d in regs["items"]] == ["nope", wrong["q2"]]
        assert regs["items"][0]["expected_output"] == ["answer 1"]

        same = (await api.get("/v1/compare", params={"base": ids[0], "candidate": ids[0]})).json()
        assert same["regressed"] is False
        missing = await api.get(f"/v1/experiments/{uuid.uuid4()}")
        assert missing.status_code == 404
        bad_scorer = await api.post(
            "/v1/experiments",
            json={"dataset_id": str(dataset.id), "name": "x", "target": "echo", "scorers": ["?"]},
        )
        assert bad_scorer.status_code == 422


async def test_items_retry_with_backoff_then_fail_after_max_attempts(dataset: Dataset) -> None:
    flaky = await _create(dataset, {"answers": GOLD, "fail_times": 1})
    assert (await run_experiment({}, str(flaky)))["status"] == "completed"
    async with get_sessionmaker()() as session:
        items = await load_items(session, flaky)
    assert {(i.status, i.attempts) for i in items} == {("done", 2)}  # one retry each

    broken = await _create(dataset, {"answers": GOLD, "fail_times": 99})
    await run_experiment({}, str(broken))
    async with get_sessionmaker()() as session:
        items = await load_items(session, broken)
    assert {(i.status, i.attempts) for i in items} == {("error", 3)}
    assert "simulated failure 3" in (items[0].error or "")


async def test_generated_items_are_rescored_not_regenerated(dataset: Dataset) -> None:
    exp_id = await _create(dataset, {"answers": GOLD})
    async with get_sessionmaker()() as session, session.begin():
        first = (await load_items(session, exp_id))[0]
        await session.execute(
            update(ExperimentItem)
            .where(ExperimentItem.id == first.id)
            .values(status="generated", output="saved before the crash", attempts=1)
        )
    await run_experiment({}, str(exp_id))
    async with get_sessionmaker()() as session:
        items = await load_items(session, exp_id)
    assert items[0].output == "saved before the crash"  # kept, only scored
    assert items[0].attempts == 1 and items[0].scores == {"exact_match": 0.0, "f1": 0.0}
    assert all(i.status == "done" for i in items)


async def test_lease_is_exclusive(dataset: Dataset) -> None:
    exp_id = await _create(dataset, {})
    assert await acquire_lease(exp_id, "worker-1") is True
    assert await acquire_lease(exp_id, "worker-2") is False
    assert (await run_experiment({}, str(exp_id)))["status"] == "skipped"


async def test_crashed_experiment_is_resumed_by_the_worker(dataset: Dataset) -> None:
    """Run part of an experiment here, 'crash' (the lease is left held, as after a kill), and
    check that the reaper hands it to the real worker, which finishes only what's left."""
    exp_id = await _create(dataset, {"answers": GOLD, "delay_s": 0.3})
    task = asyncio.create_task(run_experiment({}, str(exp_id)))
    async with get_sessionmaker()() as session:
        for _ in range(100):
            await asyncio.sleep(0.1)
            done = await session.scalar(
                select(ExperimentItem.id)
                .where(ExperimentItem.experiment_id == exp_id, ExperimentItem.status == "done")
                .limit(1)
            )
            if done is not None:
                break
            session.expire_all()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    async with get_sessionmaker()() as session, session.begin():
        before = {i.id: i for i in await load_items(session, exp_id) if i.status == "done"}
        assert 0 < len(before) < len(GOLD)
        # Simulate a hard kill: the dead worker still "holds" a lease that has expired.
        await session.execute(
            update(Experiment)
            .where(Experiment.id == exp_id)
            .values(
                status="running",
                lease_owner="dead-worker",
                lease_until=datetime.now(UTC) - timedelta(seconds=1),
                created_at=datetime.now(UTC) - timedelta(minutes=5),
            )
        )
    redis = await create_pool(RedisSettings.from_dsn(get_settings().redis_url))
    try:
        assert await resume_stalled({"redis": redis}) >= 1
    finally:
        await redis.aclose()
    async with httpx.AsyncClient(base_url=API_URL, timeout=10) as api:
        body = await _wait_done(api, str(exp_id))
    assert body["status"] == "completed"
    assert body["summary"]["scores"]["exact_match"] == {"mean": 1.0, "n": len(GOLD)}
    async with get_sessionmaker()() as session:
        after = {i.id: i for i in await load_items(session, exp_id)}
    for item_id, old in before.items():  # finished items were not redone
        assert after[item_id].finished_at == old.finished_at
        assert after[item_id].attempts == 1


async def test_slow_experiment_does_not_starve_another(dataset: Dataset) -> None:
    """Each experiment has its own threads: one stuck in long sleeps (as in rate-limit
    back-off) neither delays another nor inflates its measured latency."""
    slow = await _create(dataset, {"answers": GOLD, "delay_s": 3})
    fast = await _create(dataset, {"answers": GOLD, "delay_s": 0.2})
    async with get_sessionmaker()() as session, session.begin():
        await session.execute(update(Experiment).where(Experiment.id == slow).values(concurrency=8))
    slow_task = asyncio.create_task(run_experiment({}, str(slow)))
    await asyncio.sleep(0.2)
    t0 = asyncio.get_running_loop().time()
    await run_experiment({}, str(fast))
    elapsed = asyncio.get_running_loop().time() - t0
    await slow_task
    async with get_sessionmaker()() as session:
        items = await load_items(session, fast)
    assert elapsed < 2.5  # 8 items x 0.2 s over 3 threads, not stuck behind the slow run
    assert all(200 <= (i.latency_ms or 0) < 500 for i in items), [i.latency_ms for i in items]
