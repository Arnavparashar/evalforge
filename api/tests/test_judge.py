"""LLM judge: verdict parsing, cache key, cache behaviour, rate limiting, family guard.

No real judge calls: the HTTP client runs against an httpx MockTransport.
"""

import json
import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import delete

from evalforge_api.db import get_sessionmaker
from evalforge_api.models import JudgeCacheEntry
from evalforge_api.scoring.judge import (
    CORRECTNESS,
    CachedVerdict,
    CacheOnlyBackend,
    DbJudgeCache,
    JudgeClient,
    JudgeConfigError,
    JudgeError,
    JudgeQuotaExhausted,
    LLMJudge,
    MemoryJudgeCache,
    RateLimiter,
    Rubric,
    cache_key,
    check_judge_family,
    model_family,
    parse_verdict,
)


def _reply(content: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


class Recorder:
    """Mock judge endpoint: answers from a script and records requests."""

    def __init__(self, *responses: httpx.Response) -> None:
        self.responses = list(responses)
        self.requests: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        return self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]


class FakeSleep:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, s: float) -> None:
        self.calls.append(s)


def _client(handler: Any, *, rpm: float = 6000, sleep: Any = None) -> JudgeClient:
    return JudgeClient(
        "https://judge.test/v1/",
        "k",
        "gemini-test-flash",
        rpm=rpm,
        backoff_base_s=0.01,
        transport=httpx.MockTransport(handler),
        sleep=sleep or FakeSleep(),
    )


VERDICT_1 = '```json\n{"rationale": "Matches the reference.", "score": 1}\n```'


def test_parse_verdict_tolerates_fences_and_rejects_bad_scores() -> None:
    assert parse_verdict(VERDICT_1, CORRECTNESS) == (1, "Matches the reference.")
    assert parse_verdict('Sure! {"score": "0", "rationale": "Wrong year."}', CORRECTNESS)[0] == 0
    with pytest.raises(JudgeError, match="no JSON"):
        parse_verdict("I think it's right", CORRECTNESS)
    with pytest.raises(JudgeError, match="outside"):
        parse_verdict('{"score": 3, "rationale": ""}', CORRECTNESS)
    with pytest.raises(JudgeError, match="not an integer"):
        parse_verdict('{"score": 0.5, "rationale": ""}', CORRECTNESS)
    with pytest.raises(JudgeError, match="not a valid verdict"):
        parse_verdict('{"rationale": "no score"}', CORRECTNESS)


def test_cache_key_covers_rubric_input_output_expected_and_model() -> None:
    base = dict(input={"q": "?"}, output="1889", expected=["1889"], judge_model="m1")
    k = cache_key(CORRECTNESS, **base)  # type: ignore[arg-type]
    assert k == cache_key(CORRECTNESS, **base)  # type: ignore[arg-type]
    other_rubric = Rubric("correctness", CORRECTNESS.instructions + " Be lenient.")
    variants = [
        cache_key(other_rubric, **base),  # type: ignore[arg-type]
        cache_key(CORRECTNESS, **{**base, "input": {"q": "!"}}),  # type: ignore[arg-type]
        cache_key(CORRECTNESS, **{**base, "output": "1890"}),  # type: ignore[arg-type]
        cache_key(CORRECTNESS, **{**base, "expected": ["1890"]}),  # type: ignore[arg-type]
        cache_key(CORRECTNESS, **{**base, "judge_model": "m2"}),  # type: ignore[arg-type]
    ]
    assert len({k, *variants}) == 6


async def test_judge_scores_then_serves_reruns_from_cache() -> None:
    endpoint = Recorder(_reply(VERDICT_1))
    client = _client(endpoint)
    judge = LLMJudge(client, MemoryJudgeCache())
    args = dict(input={"question": "When?"}, output="In 1889.", expected=["1889"])
    first = await judge.score(CORRECTNESS, **args)  # type: ignore[arg-type]
    again = await judge.score(CORRECTNESS, **args)  # type: ignore[arg-type]
    assert (first.score, first.cached, again.score, again.cached) == (1.0, False, 1.0, True)
    assert again.rationale == "Matches the reference."
    assert len(endpoint.requests) == 1 and (judge.misses, judge.hits) == (1, 1)
    sent = endpoint.requests[0]
    assert sent["model"] == "gemini-test-flash" and sent["temperature"] == 0
    assert "In 1889." in sent["messages"][1]["content"]
    assert "1889" in sent["messages"][1]["content"]  # the reference goes to the judge


async def test_judge_normalises_custom_scales() -> None:
    rubric = Rubric("helpfulness", "Rate helpfulness.", min_score=1, max_score=5)
    judge = LLMJudge(
        _client(Recorder(_reply('{"rationale": "ok", "score": 4}'))), MemoryJudgeCache()
    )
    res = await judge.score(rubric, input="q", output="a")
    assert (res.raw_score, res.score) == (4, 0.75)


async def test_client_retries_429_and_reports_the_wait_separately() -> None:
    sleep = FakeSleep()
    endpoint = Recorder(
        httpx.Response(429, headers={"retry-after": "7"}), httpx.Response(503), _reply(VERDICT_1)
    )
    done = await _client(endpoint, sleep=sleep).complete([{"role": "user", "content": "x"}])
    assert len(endpoint.requests) == 3
    assert sleep.calls[0] == 7  # honours Retry-After
    assert done.retry_wait_ms >= 7000  # throttling, reported apart from model latency
    assert done.model_latency_ms < 1000


async def test_daily_quota_429_fails_fast_instead_of_retrying() -> None:
    body = {"error": {"code": 429, "message": "Generate content requests per day limit exceeded"}}
    endpoint = Recorder(httpx.Response(429, json=[body]))
    with pytest.raises(JudgeQuotaExhausted, match="daily request quota"):
        await _client(endpoint).complete([])
    assert len(endpoint.requests) == 1


async def test_client_does_not_retry_4xx() -> None:
    endpoint = Recorder(httpx.Response(400, json={"error": "bad model"}))
    with pytest.raises(JudgeError, match="400"):
        await _client(endpoint).complete([])
    assert len(endpoint.requests) == 1


async def test_rate_limiter_spaces_calls_by_rpm() -> None:
    now = [100.0]
    slept: list[float] = []

    async def sleep(s: float) -> None:
        slept.append(s)
        now[0] += s

    limiter = RateLimiter(rpm=10, clock=lambda: now[0], sleep=sleep)  # one call per 6 s
    waits = [await limiter.acquire() for _ in range(4)]
    assert waits == [0.0, 6.0, 6.0, 6.0]
    now[0] += 30  # idle long enough: next call goes straight through
    assert await limiter.acquire() == 0.0


@pytest.mark.parametrize(
    ("model", "family"),
    [
        ("gemini-3.6-flash", "google"),
        ("models/gemini-3.6-flash", "google"),
        ("openai/gpt-oss-20b", "openai"),
        ("gpt-4o-mini", "openai"),
        ("allam-2-7b", "sdaia"),
        ("meta-llama/llama-4-scout", "meta"),
        ("claude-haiku-5-5", "anthropic"),
        ("acme/widget-1", "acme"),
    ],
)
def test_model_family(model: str, family: str) -> None:
    assert model_family(model) == family


def test_judge_must_differ_from_app_family() -> None:
    check_judge_family("gemini-3.6-flash", {"openai/gpt-oss-20b", "allam-2-7b"})
    with pytest.raises(JudgeConfigError, match="same model family"):
        check_judge_family("gpt-4o-mini", {"openai/gpt-oss-20b"})


async def test_db_cache_persists_across_judge_instances() -> None:
    """Postgres-backed cache: a second judge (e.g. a later CLI run) makes no calls."""
    rubric = Rubric(f"test-{uuid.uuid4().hex[:8]}", "Is it right?")
    cache = DbJudgeCache(get_sessionmaker())
    try:
        first_endpoint = Recorder(_reply('{"rationale": "yes", "score": 1}'))
        first = LLMJudge(_client(first_endpoint), cache)
        assert (await first.score(rubric, input="q", output="a")).cached is False

        second_endpoint = Recorder(_reply('{"rationale": "never called", "score": 0}'))
        second = LLMJudge(_client(second_endpoint), cache)
        res = await second.score(rubric, input="q", output="a")
        assert (res.cached, res.score, res.rationale) == (True, 1.0, "yes")
        assert second_endpoint.requests == []
    finally:
        async with get_sessionmaker()() as session, session.begin():
            await session.execute(
                delete(JudgeCacheEntry).where(JudgeCacheEntry.rubric_name == rubric.name)
            )


async def test_cache_only_judge_serves_recorded_verdicts_and_refuses_the_rest() -> None:
    """CI has no judge key: recorded verdicts are served, anything else is an error."""
    cache = MemoryJudgeCache()
    judge = LLMJudge(CacheOnlyBackend("gemini-x"), cache)
    args: dict[str, Any] = {"input": {"q": "capital?"}, "output": "Paris", "expected": ["Paris"]}
    key = cache_key(CORRECTNESS, args["input"], "Paris", ["Paris"], "gemini-x")
    await cache.put(key, CORRECTNESS, "gemini-x", CachedVerdict(1, "Matches."))
    r = await judge.score(CORRECTNESS, **args)
    assert (r.score, r.cached) == (1.0, True)
    with pytest.raises(JudgeError, match="no recorded gemini-x verdict"):
        await judge.score(CORRECTNESS, **(args | {"output": "Lyon"}))
