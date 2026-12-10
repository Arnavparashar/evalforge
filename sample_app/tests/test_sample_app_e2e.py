"""Phase 2 e2e: versions A, B and C run end to end and their traces land in the platform.

Real SDK -> real API -> queue -> worker -> Postgres. The LLM is a stub so the test is free and
deterministic in CI; `make sample-app` runs the same code against the real provider.
"""

import asyncio
import os
import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import delete, select

import evalforge
from evalforge import _tracing
from evalforge_api.auth import get_or_create_project, issue_key
from evalforge_api.db import get_sessionmaker
from evalforge_api.models import Project, Span, Trace
from sample_app.app import RagApp, load_questions
from sample_app.llm import ChatResult
from sample_app.versions import VERSIONS

API_URL = os.environ.get("API_URL", "http://api:8000")
N_QUESTIONS = 4


class StubLLM:
    def chat(self, model: str, messages: list[dict[str, str]], **_: Any) -> ChatResult:
        return ChatResult(
            f"answer from {model}", model, prompt_tokens=50, completion_tokens=3, retry_wait_ms=120
        )


@pytest.fixture
async def project() -> Any:
    sm = get_sessionmaker()
    async with sm() as session, session.begin():
        project = await get_or_create_project(session, f"test-sample-{uuid.uuid4().hex[:8]}")
        issued = await issue_key(session, project)
    yield project.id, issued.raw
    _tracing.shutdown(timeout_s=0)
    _tracing._client = None
    async with sm() as session, session.begin():
        await session.execute(delete(Project).where(Project.id == project.id))


async def test_all_three_versions_send_traces_with_version_metadata(project: Any) -> None:
    project_id, key = project
    evalforge.init(api_key=key, base_url=API_URL, flush_interval=0.05)
    questions = load_questions()[:N_QUESTIONS]

    def run_all() -> None:
        for name in "ABC":
            app = RagApp(VERSIONS[name], StubLLM())
            for q in questions:
                app.answer(q.question, question_id=q.id)

    await asyncio.to_thread(run_all)
    assert await asyncio.to_thread(evalforge.flush, 10)

    expected = 3 * N_QUESTIONS
    traces: list[Trace] = []
    for _ in range(100):
        async with get_sessionmaker()() as session:
            traces = list(
                await session.scalars(select(Trace).where(Trace.project_id == project_id))
            )
            n_spans = len(
                list(await session.scalars(select(Span.id).where(Span.project_id == project_id)))
            )
        if len(traces) == expected and n_spans == 2 * expected:
            break
        await asyncio.sleep(0.1)
    assert len(traces) == expected, "traces did not arrive"
    assert n_spans == 2 * expected

    by_version: dict[str, list[Trace]] = {}
    for t in traces:
        by_version.setdefault(t.metadata_["app_version"], []).append(t)
    assert {v: len(ts) for v, ts in by_version.items()} == dict.fromkeys("ABC", N_QUESTIONS)
    for name, ts in by_version.items():
        v = VERSIONS[name]
        for t in ts:
            assert t.metadata_["model"] == v.model
            assert t.metadata_["prompt_template_hash"] == v.prompt_template_hash
            assert t.output == f"answer from {v.model}"

    # retry_wait_ms survives SDK -> API -> worker -> Postgres -> read API.
    async with get_sessionmaker()() as session:
        waits = set(
            await session.scalars(
                select(Span.retry_wait_ms).where(Span.project_id == project_id, Span.kind == "llm")
            )
        )
    assert waits == {120}
    async with httpx.AsyncClient(base_url=API_URL) as client:
        detail = (await client.get(f"/v1/traces/{traces[0].id}")).json()
    gen = next(s for s in detail["spans"] if s["kind"] == "llm")
    assert gen["retry_wait_ms"] == 120
    assert gen["model_latency_ms"] == max(0.0, gen["latency_ms"] - 120)
