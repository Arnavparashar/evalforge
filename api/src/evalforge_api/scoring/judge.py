"""LLM-as-judge scorer.

A rubric plus (input, output, expected) goes to a judge model through any OpenAI-compatible
endpoint; the judge answers with JSON `{"rationale": ..., "score": ...}`. Results are cached
by a hash of everything that can change the verdict, so re-scoring is free.
"""

import asyncio
import hashlib
import json
import logging
import random
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from typing import Any, Protocol

import httpx
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from evalforge_api.models import JudgeCacheEntry
from evalforge_api.scoring.code import as_text

log = logging.getLogger(__name__)


class JudgeError(RuntimeError):
    pass


class JudgeQuotaExhausted(JudgeError):
    """A daily quota is used up: retrying today won't help, so the run stops."""


class JudgeConfigError(ValueError):
    pass


def _is_daily_quota(body: str) -> bool:
    # Gemini names the quota that tripped, e.g. "GenerateRequestsPerDayPerProjectPerModel".
    return "PerDay" in body or "per day" in body.lower()


# ---- rubrics -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Rubric:
    name: str
    instructions: str
    min_score: int = 0
    max_score: int = 1

    def __post_init__(self) -> None:
        if self.max_score <= self.min_score:
            raise JudgeConfigError("max_score must be greater than min_score")


CORRECTNESS = Rubric(
    name="correctness",
    instructions=(
        "Decide whether the response correctly answers the question in the input, using the "
        "reference answers as ground truth.\n"
        "Score 1 if the response states an answer that means the same as any reference answer. "
        "Paraphrases, extra words, full sentences and additional correct detail are fine.\n"
        "Score 0 if the stated answer differs from the references, is missing, claims the "
        "question cannot be answered, or hedges between several candidates.\n"
        "Judge the substance only, not the length or style."
    ),
)

RUBRICS: dict[str, Rubric] = {CORRECTNESS.name: CORRECTNESS}

SYSTEM_PROMPT = (
    "You are a strict, impartial evaluator. Apply the rubric exactly as written and nothing "
    "else. Reply with only a JSON object."
)


def build_messages(rubric: Rubric, input: Any, output: Any, expected: Any) -> list[dict[str, str]]:
    user = (
        f"## Rubric: {rubric.name}\n{rubric.instructions}\n"
        f"Score scale: an integer from {rubric.min_score} to {rubric.max_score}.\n\n"
        f"## Input\n{as_text(input)}\n\n"
        f"## Reference (expected output)\n{as_text(expected) if expected is not None else '(none)'}"
        f"\n\n## Response to evaluate\n{as_text(output)}\n\n"
        'Reply with only: {"rationale": "<at most two sentences>", "score": <integer>}'
    )
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}]


def cache_key(rubric: Rubric, input: Any, output: Any, expected: Any, judge_model: str) -> str:
    """SHA-256 over (rubric, input, output, expected, judge model), canonical JSON."""
    payload = {
        "rubric": asdict(rubric),
        "input": input,
        "output": output,
        "expected": expected,
        "judge_model": judge_model,
    }
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


def parse_verdict(text: str, rubric: Rubric) -> tuple[int, str]:
    """Pull `{"rationale", "score"}` out of the reply (tolerates code fences and chatter)."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise JudgeError(f"judge reply has no JSON object: {text[:200]!r}")
    try:
        data = json.loads(text[start : end + 1])
        score = data["score"]
        rationale = str(data.get("rationale", "")).strip()
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise JudgeError(f"judge reply is not a valid verdict: {text[:200]!r}") from exc
    if isinstance(score, str) and re.fullmatch(r"-?\d+", score.strip()):
        score = int(score)
    if isinstance(score, bool) or not isinstance(score, int | float) or score != int(score):
        raise JudgeError(f"judge score is not an integer: {score!r}")
    if not rubric.min_score <= score <= rubric.max_score:
        raise JudgeError(f"judge score {score} is outside {rubric.min_score}..{rubric.max_score}")
    return int(score), rationale[:1000]


# ---- model family guard --------------------------------------------------------------------

_FAMILIES = (
    ("gemini", "google"),
    ("gemma", "google"),
    ("gpt", "openai"),
    ("o1", "openai"),
    ("o3", "openai"),
    ("o4", "openai"),
    ("claude", "anthropic"),
    ("llama", "meta"),
    ("allam", "sdaia"),
    ("qwen", "alibaba"),
    ("mistral", "mistral"),
    ("mixtral", "mistral"),
    ("deepseek", "deepseek"),
)


def model_family(model: str) -> str:
    """Best-effort vendor family from a model ID like `openai/gpt-oss-20b` or `gemini-3.6-flash`."""
    name = model.lower().strip()
    org, _, base = name.rpartition("/")
    for prefix, family in _FAMILIES:
        if base.startswith(prefix):
            return family
    return org or re.split(r"[-_.:]", base, maxsplit=1)[0]


def check_judge_family(judge_model: str, app_models: set[str]) -> None:
    """Refuse a judge from the same family as the app under test (self-preference bias)."""
    judge = model_family(judge_model)
    clash = sorted(m for m in app_models if model_family(m) == judge)
    if clash:
        raise JudgeConfigError(
            f"judge {judge_model!r} is the same model family ({judge}) as the app: {clash}"
        )


# ---- cache ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class CachedVerdict:
    raw_score: int
    rationale: str


class JudgeCache(Protocol):
    async def get(self, key: str) -> CachedVerdict | None: ...

    async def put(self, key: str, rubric: Rubric, judge_model: str, v: CachedVerdict) -> None: ...


class MemoryJudgeCache:
    def __init__(self) -> None:
        self.entries: dict[str, CachedVerdict] = {}

    async def get(self, key: str) -> CachedVerdict | None:
        return self.entries.get(key)

    async def put(self, key: str, rubric: Rubric, judge_model: str, v: CachedVerdict) -> None:
        self.entries[key] = v


class DbJudgeCache:
    """Postgres-backed cache (table `judge_cache`); shared by every process."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sm = sessionmaker

    async def get(self, key: str) -> CachedVerdict | None:
        async with self._sm() as session:
            row = await session.get(JudgeCacheEntry, key)
        return None if row is None else CachedVerdict(int(row.score), row.rationale)

    async def put(self, key: str, rubric: Rubric, judge_model: str, v: CachedVerdict) -> None:
        async with self._sm() as session, session.begin():
            await session.execute(
                insert(JudgeCacheEntry)
                .values(
                    key=key,
                    judge_model=judge_model,
                    rubric_name=rubric.name,
                    score=v.raw_score,
                    rationale=v.rationale,
                )
                .on_conflict_do_nothing(index_elements=[JudgeCacheEntry.key])
            )


# ---- client --------------------------------------------------------------------------------


class RateLimiter:
    """Spaces calls at least 60/rpm seconds apart (free tiers count requests per minute)."""

    def __init__(
        self,
        rpm: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.interval_s = 60.0 / rpm
        self._clock, self._sleep = clock, sleep
        self._next = float("-inf")
        self._lock = asyncio.Lock()

    async def acquire(self) -> float:
        """Wait for a slot; returns the seconds waited."""
        async with self._lock:
            wait = max(0.0, self._next - self._clock())
            if wait:
                await self._sleep(wait)
            self._next = self._clock() + self.interval_s
            return wait


@dataclass(frozen=True)
class Completion:
    text: str
    retry_wait_ms: float  # rate limiter + retry backoff, not model time
    model_latency_ms: float


class JudgeClient:
    """OpenAI-compatible chat client for the judge: rate-limited, retries 429/5xx."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        *,
        rpm: float,
        timeout_s: float = 120.0,
        max_retries: int = 6,
        backoff_base_s: float = 2.0,
        backoff_max_s: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.model = model
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout_s,
            transport=transport,
        )
        self.limiter = RateLimiter(rpm, sleep=sleep)
        self._sleep = sleep
        self._max_retries = max_retries
        self._backoff = (backoff_base_s, backoff_max_s)
        self.calls = 0

    async def complete(self, messages: list[dict[str, str]]) -> Completion:
        body = {
            "model": self.model,
            "messages": messages,
            "temperature": 0,
            "max_tokens": 1024,
            "reasoning_effort": "low",
        }
        waited = 0.0
        for attempt in range(self._max_retries + 1):
            waited += await self.limiter.acquire()
            t0 = time.monotonic()
            self.calls += 1
            try:
                resp = await self._http.post("/chat/completions", json=body)
            except httpx.TransportError as exc:
                if attempt == self._max_retries:
                    raise JudgeError(f"judge request failed: {exc}") from exc
                waited += time.monotonic() - t0 + await self._backoff_sleep(attempt, None)
                continue
            if resp.status_code == 429 and _is_daily_quota(resp.text):
                raise JudgeQuotaExhausted(
                    f"judge model {self.model!r} hit its daily request quota; "
                    "cached verdicts are kept, rerun after the quota resets"
                )
            if resp.status_code == 429 or resp.status_code >= 500:
                if attempt == self._max_retries:
                    raise JudgeError(f"judge returned {resp.status_code}: {resp.text[:300]}")
                retry_after = resp.headers.get("retry-after")
                waited += time.monotonic() - t0 + await self._backoff_sleep(attempt, retry_after)
                continue
            if resp.status_code >= 400:
                raise JudgeError(f"judge returned {resp.status_code}: {resp.text[:300]}")
            data = resp.json()
            data = data[0] if isinstance(data, list) else data
            text = (data["choices"][0]["message"].get("content") or "").strip()
            return Completion(text, waited * 1000, (time.monotonic() - t0) * 1000)
        raise AssertionError("unreachable")

    async def _backoff_sleep(self, attempt: int, retry_after: str | None) -> float:
        try:
            delay = float(retry_after) if retry_after else None
        except ValueError:
            delay = None
        if delay is None:
            base, cap = self._backoff
            delay = min(cap, base * 2**attempt) * random.uniform(0.5, 1.0)
        log.warning("judge call throttled or failed; retrying", extra={"delay_s": round(delay, 1)})
        await self._sleep(delay)
        return delay

    async def aclose(self) -> None:
        await self._http.aclose()


class ChatBackend(Protocol):
    model: str

    async def complete(self, messages: list[dict[str, str]]) -> Completion: ...


class CacheOnlyBackend:
    """A judge backend with no model behind it: verdicts come only from the cache.

    Used where there is no judge API key (CI): recorded verdicts are loaded into the cache
    and anything not recorded is an error, never a silent pass."""

    def __init__(self, model: str) -> None:
        self.model = model

    async def complete(self, messages: list[dict[str, str]]) -> Completion:
        raise JudgeError(
            f"no recorded {self.model} verdict for this output and no judge API key to ask; "
            "re-record verdicts with `make gate-record`"
        )


# ---- judge ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class JudgeResult:
    score: float  # normalised to [0, 1]
    raw_score: int
    rationale: str
    cached: bool
    judge_model: str
    retry_wait_ms: float = 0.0


class LLMJudge:
    def __init__(self, backend: ChatBackend, cache: JudgeCache) -> None:
        self.backend = backend
        self.cache = cache
        self.hits = self.misses = 0

    async def score(
        self, rubric: Rubric, *, input: Any, output: Any, expected: Any = None
    ) -> JudgeResult:
        model = self.backend.model
        key = cache_key(rubric, input, output, expected, model)
        span = rubric.max_score - rubric.min_score
        if (hit := await self.cache.get(key)) is not None:
            self.hits += 1
            norm = (hit.raw_score - rubric.min_score) / span
            return JudgeResult(norm, hit.raw_score, hit.rationale, True, model)
        self.misses += 1
        done = await self.backend.complete(build_messages(rubric, input, output, expected))
        raw, rationale = parse_verdict(done.text, rubric)
        await self.cache.put(key, rubric, model, CachedVerdict(raw, rationale))
        norm = (raw - rubric.min_score) / span
        return JudgeResult(norm, raw, rationale, False, model, done.retry_wait_ms)
