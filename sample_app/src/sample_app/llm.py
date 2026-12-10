"""Thin LLM provider interface plus an OpenAI-compatible implementation.

The same client talks to OpenAI, Groq, a local Ollama server or anything else that serves
`POST {base_url}/chat/completions`. Configuration comes from the environment:
`LLM_BASE_URL` and `LLM_API_KEY`.
"""

import logging
import os
import random
import time
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ChatResult:
    text: str
    model: str
    prompt_tokens: int | None
    completion_tokens: int | None
    # Wall time before the attempt that succeeded: retry backoff, Retry-After waits and failed
    # attempts. Reported separately so latency comparisons reflect the model, not throttling.
    retry_wait_ms: float = 0.0


class LLMError(RuntimeError):
    pass


class RateLimiter(Protocol):
    def acquire(self) -> float:
        """Block until a request may be sent; return the seconds waited."""
        ...


class Provider(Protocol):
    def chat(
        self,
        model: str,
        messages: list[dict[str, str]],
        *,
        temperature: float,
        max_tokens: int,
        extra: dict[str, Any] | None = None,
    ) -> ChatResult: ...


class OpenAICompatibleClient:
    """Chat completions over HTTP, with retries on 429/5xx/network errors."""

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        *,
        timeout_s: float = 60.0,
        max_retries: int = 6,
        backoff_base_s: float = 1.0,
        backoff_max_s: float = 30.0,
        transport: httpx.BaseTransport | None = None,
        rate_limiter: RateLimiter | None = None,
    ) -> None:
        # Strip: a stray space after `=` in .env would otherwise break the Authorization header.
        base_url = (base_url or os.environ.get("LLM_BASE_URL") or "").strip()
        api_key = (api_key or os.environ.get("LLM_API_KEY") or "").strip()
        if not base_url:
            raise LLMError("LLM_BASE_URL is not set")
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._http = httpx.Client(
            base_url=base_url.rstrip("/"), headers=headers, timeout=timeout_s, transport=transport
        )
        self._limiter = rate_limiter
        self._max_retries = max_retries
        self._backoff_base_s = backoff_base_s
        self._backoff_max_s = backoff_max_s

    def chat(
        self,
        model: str,
        messages: list[dict[str, str]],
        *,
        temperature: float,
        max_tokens: int,
        extra: dict[str, Any] | None = None,
    ) -> ChatResult:
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            **(extra or {}),
        }
        started = time.monotonic()
        for attempt in range(self._max_retries + 1):
            if self._limiter is not None:
                self._limiter.acquire()  # counted in retry_wait_ms: it isn't model time
            attempt_started = time.monotonic()
            try:
                resp = self._http.post("/chat/completions", json=body)
            except httpx.TransportError as exc:
                if attempt == self._max_retries:
                    raise LLMError(f"LLM request failed: {exc}") from exc
                self._sleep(attempt, None, reason=str(exc))
                continue
            if resp.status_code == 429 or resp.status_code >= 500:
                if attempt == self._max_retries:
                    raise LLMError(f"LLM returned {resp.status_code}: {resp.text[:300]}")
                self._sleep(attempt, resp.headers.get("retry-after"), reason=str(resp.status_code))
                continue
            if resp.status_code >= 400:
                raise LLMError(f"LLM returned {resp.status_code}: {resp.text[:300]}")
            data = resp.json()
            usage = data.get("usage") or {}
            return ChatResult(
                text=(data["choices"][0]["message"].get("content") or "").strip(),
                model=data.get("model", model),
                prompt_tokens=usage.get("prompt_tokens"),
                completion_tokens=usage.get("completion_tokens"),
                retry_wait_ms=(attempt_started - started) * 1000,
            )
        raise AssertionError("unreachable")

    def _sleep(self, attempt: int, retry_after: str | None, *, reason: str) -> None:
        try:
            delay = float(retry_after) if retry_after else None
        except ValueError:
            delay = None
        if delay is None:
            delay = min(self._backoff_max_s, self._backoff_base_s * 2**attempt)
            delay *= random.uniform(0.5, 1.0)
        log.warning("LLM call failed (%s); retrying in %.1fs", reason, delay)
        time.sleep(delay)

    def close(self) -> None:
        self._http.close()
