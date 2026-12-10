"""The gate CLI end to end: real worker, real compare, deterministic echo target."""

import json
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import delete

from evalforge_api.auth import get_or_create_project
from evalforge_api.datasets import ItemIn, add_version
from evalforge_api.db import get_sessionmaker
from evalforge_api.models import Dataset, Project

GOLD = {f"q{i}": f"answer {i}" for i in range(20)}


@pytest.fixture
async def project() -> AsyncIterator[str]:
    name = f"test-gate-{uuid.uuid4().hex[:8]}"
    sm = get_sessionmaker()
    async with sm() as session, session.begin():
        p = await get_or_create_project(session, name)
        ds = Dataset(project_id=p.id, name="qa")
        session.add(ds)
        await session.flush()
        items = [ItemIn(input={"question": q}, expected_output=[a]) for q, a in GOLD.items()]
        await add_version(session, ds, items)
        pid = p.id
    yield name
    async with sm() as session, session.begin():
        await session.execute(delete(Project).where(Project.id == pid))


def _gate(project: str, candidate: dict[str, object]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable, "-m", "evalforge_api.cli", "gate",
            "--project", project, "--dataset", "qa", "--target", "echo",
            "--baseline", json.dumps({"answers": GOLD}),
            "--candidate", json.dumps(candidate),
            "--scorers", "f1,exact_match", "--block", "f1",
        ],
        capture_output=True, text=True, timeout=120,
    )  # fmt: skip


async def test_gate_passes_an_unchanged_candidate(project: str) -> None:
    r = _gate(project, {"answers": GOLD})
    assert r.returncode == 0, r.stderr
    assert r.stdout.startswith("## Evalforge gate: ✅ PASS")


async def test_gate_fails_a_regressed_candidate(project: str) -> None:
    worse = GOLD | {f"q{i}": "wrong" for i in range(2)}  # 2/20 items: F1 mean -0.10
    r = _gate(project, {"answers": worse})
    assert r.returncode == 1, r.stderr
    assert "## Evalforge gate: ❌ FAIL" in r.stdout
    assert "f1 dropped 0.100" in r.stdout
    assert "Regressed items (first 2 of 2)" in r.stdout


async def test_gate_errors_when_the_candidate_cannot_be_scored(project: str) -> None:
    r = _gate(project, {"answers": GOLD, "fail_times": 99})  # every item errors out
    assert r.returncode == 2, r.stderr
    assert "## Evalforge gate: ⚠️ ERROR" in r.stdout
    assert "simulated failure" in r.stdout
