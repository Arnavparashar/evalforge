"""Unit tests for the sample app: no network, no real LLM."""

import json
import time
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

import evalforge
from evalforge import _tracing
from evalforge._exporter import SendResult
from sample_app.app import RagApp, load_corpus, load_questions
from sample_app.bm25 import BM25, tokenize
from sample_app.llm import ChatResult, LLMError, OpenAICompatibleClient
from sample_app.pricing import cost_usd
from sample_app.squad_metrics import exact_match, f1
from sample_app.versions import RELEASE_VERSION, TEMPERATURE, VERSIONS, get_version


class FakeLLM:
    def __init__(self, reply: str = "1889") -> None:
        self.reply = reply
        self.calls: list[dict[str, Any]] = []

    def chat(self, model: str, messages: list[dict[str, str]], **kwargs: Any) -> ChatResult:
        self.calls.append({"model": model, "messages": messages, **kwargs})
        return ChatResult(self.reply, model, prompt_tokens=100, completion_tokens=5)


@pytest.fixture
def captured() -> Iterator[list[dict[str, Any]]]:
    batches: list[dict[str, Any]] = []

    def sender(body: bytes) -> SendResult:
        batches.append(json.loads(body))
        return SendResult.OK

    _tracing.init(api_key="ef_test", sender=sender, flush_interval=0.01)
    yield batches
    _tracing.shutdown(timeout_s=0)
    _tracing._client = None


# ---- versions ------------------------------------------------------------------------------


def test_versions_differ_only_in_the_variable_under_test() -> None:
    a, b, c = VERSIONS["A"], VERSIONS["B"], VERSIONS["C"]
    # B: same model, different prompt.
    assert a.model == b.model and a.prompt_template_hash != b.prompt_template_hash
    # C: same prompt, different model.
    assert a.prompt_template_hash == c.prompt_template_hash and a.model != c.model
    assert a.user_template == b.user_template == c.user_template
    assert TEMPERATURE == 0
    assert len(a.prompt_template_hash) == 12


def test_version_selected_by_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SAMPLE_APP_VERSION", "c")
    assert get_version().name == "C"
    assert get_version("b").name == "B"
    monkeypatch.delenv("SAMPLE_APP_VERSION")
    assert get_version().name == RELEASE_VERSION  # what the commit ships
    with pytest.raises(ValueError, match="unknown version"):
        get_version("Z")


# ---- retrieval -----------------------------------------------------------------------------


def test_bm25_ranks_the_matching_document_first_and_is_deterministic() -> None:
    docs = {
        "paris": "The Eiffel Tower is in Paris and was completed in 1889.",
        "rome": "The Colosseum is an amphitheatre in Rome.",
        "tie-1": "unrelated text about rivers",
        "tie-2": "unrelated text about rivers",
    }
    index = BM25(docs)
    assert index.search("When was the Eiffel Tower completed?", 2)[0].doc_id == "paris"
    assert [h.doc_id for h in index.search("rivers", 2)] == ["tie-1", "tie-2"]  # corpus order
    assert index.search("zzz", 3) == []
    assert tokenize("What is THE Eiffel-Tower?") == ["eiffel", "tower"]


def test_committed_subset_is_well_formed_and_bm25_finds_most_gold_paragraphs() -> None:
    corpus, questions = load_corpus(), load_questions()
    assert 50 <= len(questions) <= 100
    assert len({q.id for q in questions}) == len(questions)
    assert all(q.context_id in corpus and q.answers for q in questions)
    index = BM25({i: f"{d['title']}. {d['text']}" for i, d in corpus.items()})
    hits = sum(q.context_id in [h.doc_id for h in index.search(q.question, 3)] for q in questions)
    assert hits / len(questions) >= 0.7


# ---- metrics -------------------------------------------------------------------------------


def test_squad_metrics_match_the_official_normalisation() -> None:
    assert exact_match("The Eiffel Tower.", ["eiffel tower"]) == 1.0
    assert exact_match("It was 1889", ["1889"]) == 0.0
    assert f1("It was 1889", ["1889"]) == pytest.approx(0.5)  # P=1/3, R=1
    assert f1("nothing", ["1889", "in 1889"]) == 0.0
    assert f1("in 1889", ["1889", "in 1889"]) == 1.0


def test_cost_uses_price_table_and_is_unknown_for_unpriced_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SAMPLE_APP_PRICES", json.dumps({"m": [1.0, 2.0]}))
    assert cost_usd("m", 1_000_000, 500_000) == pytest.approx(2.0)
    assert cost_usd("unpriced", 10, 10) is None
    assert cost_usd("m", None, 10) is None


# ---- app + tracing -------------------------------------------------------------------------


def test_every_trace_carries_version_model_and_prompt_hash(
    captured: list[dict[str, Any]],
) -> None:
    llm = FakeLLM()
    q = load_questions()[0]
    for name in "ABC":
        app = RagApp(VERSIONS[name], llm)
        ans = app.answer(q.question, question_id=q.id)
        assert ans.text == "1889" and len(ans.retrieved_ids) == 3
    assert evalforge.flush(timeout_s=2)

    traces = [t for b in captured for t in b["traces"]]
    spans = [s for b in captured for s in b["spans"]]
    assert len(traces) == 3 and len(spans) == 6
    for t in traces:
        v = VERSIONS[t["metadata"]["app_version"]]
        assert t["metadata"]["model"] == v.model
        assert t["metadata"]["prompt_template_hash"] == v.prompt_template_hash
        assert t["metadata"]["temperature"] == 0
        assert t["metadata"]["question_id"] == q.id
    llm_spans = [s for s in spans if s["kind"] == "llm"]
    assert {s["model"] for s in llm_spans} == {VERSIONS["A"].model, VERSIONS["C"].model}
    assert all((s["prompt_tokens"], s["completion_tokens"]) == (100, 5) for s in llm_spans)
    assert all(s["retry_wait_ms"] == 0 for s in llm_spans)
    # Every call used temperature 0 and the version's own system prompt.
    assert all(c["temperature"] == 0 for c in llm.calls)
    assert [c["messages"][0]["content"] for c in llm.calls] == [
        VERSIONS[n].system_prompt for n in "ABC"
    ]


# ---- LLM client ----------------------------------------------------------------------------


def _client(handler: Any) -> OpenAICompatibleClient:
    return OpenAICompatibleClient(
        "http://llm.test/v1",
        "sk-test",
        transport=httpx.MockTransport(handler),
        backoff_base_s=0.01,
        backoff_max_s=0.02,
    )


def _ok(text: str = "1889") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": "m",
            "choices": [{"message": {"content": f" {text} "}}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 2},
        },
    )


def test_client_sends_openai_compatible_request() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _ok()

    result = _client(handler).chat(
        "m", [{"role": "user", "content": "q"}], temperature=0, max_tokens=8, extra={"seed": 0}
    )
    assert result == ChatResult("1889", "m", 7, 2, retry_wait_ms=result.retry_wait_ms)
    assert result.retry_wait_ms < 50  # first attempt succeeded: no waiting
    req = seen[0]
    assert req.url == "http://llm.test/v1/chat/completions"
    assert req.headers["authorization"] == "Bearer sk-test"
    body = json.loads(req.content)
    assert (body["temperature"], body["max_tokens"], body["seed"]) == (0, 8, 0)


def test_client_retries_rate_limits_then_succeeds() -> None:
    responses = [httpx.Response(429, headers={"retry-after": "0"}), httpx.Response(503), _ok()]
    result = _client(lambda _: responses.pop(0)).chat("m", [], temperature=0, max_tokens=8)
    assert result.text == "1889" and responses == []


def test_client_reports_retry_wait_separately_from_model_time() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        if not calls:
            calls.append(1)
            return httpx.Response(429, headers={"retry-after": "0.3"})
        time.sleep(0.05)  # the "model" call itself
        return _ok()

    calls: list[int] = []
    t0 = time.monotonic()
    result = _client(handler).chat("m", [], temperature=0, max_tokens=8)
    total_ms = (time.monotonic() - t0) * 1000
    assert 300 <= result.retry_wait_ms < 450  # the Retry-After wait, not the model's 50 ms
    assert total_ms - result.retry_wait_ms >= 50


def test_client_does_not_retry_client_errors() -> None:
    calls = []

    def handler(_: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(400, json={"error": "bad model"})

    with pytest.raises(LLMError, match="400"):
        _client(handler).chat("m", [], temperature=0, max_tokens=8)
    assert len(calls) == 1
