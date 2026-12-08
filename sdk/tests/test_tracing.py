import asyncio
import uuid
from datetime import datetime

import pytest
from sdk_fakes import FakeSender

import evalforge
from evalforge import _tracing


def test_decorator_records_trace_with_nested_spans(sender: FakeSender) -> None:
    @evalforge.observe(name="retrieve", kind="retrieval")
    def retrieve(query: str) -> list[str]:
        return ["doc-1", "doc-2"]

    @evalforge.observe(name="qa")
    def answer(question: str, top_k: int = 2) -> str:
        docs = retrieve(question)
        with evalforge.span("generate", kind="llm", model="small-model", input=docs) as s:
            s.update(output="42", prompt_tokens=10, completion_tokens=3, cost_usd=0.0001)
        return "42"

    assert answer("meaning of life?") == "42"
    assert evalforge.flush(2)

    [trace] = sender.traces
    assert trace["name"] == "qa"
    assert trace["input"] == {"question": "meaning of life?"}
    assert trace["output"] == "42"
    assert trace["status"] == "ok"
    assert datetime.fromisoformat(trace["end_time"]) >= datetime.fromisoformat(trace["start_time"])

    spans = {s["name"]: s for s in sender.spans}
    assert set(spans) == {"retrieve", "generate"}
    for s in spans.values():
        assert s["trace_id"] == trace["id"]
        assert s["parent_span_id"] is None  # direct children of the trace
    gen = spans["generate"]
    assert gen["kind"] == "llm"
    assert gen["model"] == "small-model"
    assert (gen["prompt_tokens"], gen["completion_tokens"], gen["cost_usd"]) == (10, 3, 0.0001)
    assert spans["retrieve"]["output"] == ["doc-1", "doc-2"]


def test_spans_nest_under_parent_span(sender: FakeSender) -> None:
    with evalforge.trace("t"), evalforge.span("outer") as outer, evalforge.span("inner") as inner:
        pass
    evalforge.flush(2)
    by_name = {s["name"]: s for s in sender.spans}
    assert by_name["inner"]["parent_span_id"] == str(outer.id)
    assert by_name["inner"]["id"] == str(inner.id)


def test_async_functions_are_traced(sender: FakeSender) -> None:
    @evalforge.observe
    async def step(x: int) -> int:
        await asyncio.sleep(0)
        return x + 1

    @evalforge.observe
    async def pipeline(x: int) -> int:
        return await step(await step(x))

    assert asyncio.run(pipeline(1)) == 3
    evalforge.flush(2)
    assert len(sender.traces) == 1
    assert len(sender.spans) == 2
    assert all(s["trace_id"] == sender.traces[0]["id"] for s in sender.spans)


def test_exception_is_recorded_and_reraised_unchanged(sender: FakeSender) -> None:
    class Boom(Exception):
        pass

    @evalforge.observe
    def fails() -> None:
        raise Boom("model timed out")

    with pytest.raises(Boom, match="model timed out"):
        fails()
    evalforge.flush(2)
    [trace] = sender.traces
    assert trace["status"] == "error"
    assert trace["error"] == "Boom: model timed out"


def test_span_without_trace_starts_one(sender: FakeSender) -> None:
    with evalforge.span("lonely", kind="llm") as s:
        s.update(output="hi")
    evalforge.flush(2)
    [trace] = sender.traces
    [span] = sender.spans
    assert span["trace_id"] == trace["id"]
    assert trace["output"] == "hi"


def test_client_supplied_ids_are_used(sender: FakeSender) -> None:
    tid, sid = uuid.uuid4(), uuid.uuid4()
    with evalforge.trace("t", id=tid), evalforge.span("s", id=sid):
        pass
    evalforge.flush(2)
    assert sender.traces[0]["id"] == str(tid)
    assert sender.spans[0]["id"] == str(sid)


def test_unserializable_values_do_not_break_recording(sender: FakeSender) -> None:
    class Opaque:
        def __repr__(self) -> str:
            raise RuntimeError("no repr")

    @evalforge.observe
    def f(x: object) -> float:
        return float("nan")

    assert f(Opaque()) != f(Opaque())  # NaN; the call itself is unaffected
    evalforge.flush(2)
    assert sender.traces[0]["input"] == {"x": "<unserializable>"}
    assert sender.traces[0]["output"] is None  # NaN is not valid JSON


def test_missing_api_key_disables_tracing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EVALFORGE_API_KEY", raising=False)
    _tracing.init()

    @evalforge.observe
    def f() -> int:
        return 7

    assert f() == 7
    assert evalforge.flush(0.1)
    assert evalforge.exporter_stats() == {"sent": 0, "dropped": 0, "pending": 0}


def test_api_key_is_read_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVALFORGE_API_KEY", "ef_from_env")
    monkeypatch.setenv("EVALFORGE_BASE_URL", "http://example.invalid:1")
    _tracing._client = None
    client = _tracing._get_client()
    assert client.exporter is not None
    assert client.exporter._api_key == "ef_from_env"
    assert client.exporter._url == "http://example.invalid:1/v1/ingest"


def test_internal_sdk_failure_never_reaches_the_host(
    sender: FakeSender, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object, **__: object) -> None:
        raise RuntimeError("sdk bug")

    monkeypatch.setattr(_tracing.Observation, "_record", broken)
    monkeypatch.setattr(_tracing, "to_jsonable", broken)

    @evalforge.observe
    def f(x: int) -> int:
        return x * 2

    assert f(21) == 42
    with evalforge.span("s") as s:
        s.update(output=object())
