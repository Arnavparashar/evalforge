"""Record LLM responses once, then replay them without a network or an API key.

CI has no model keys, so the eval gate replays committed recordings. A recording is keyed
by a hash of the exact request: model, full messages (prompt template, retrieved context,
question) and sampling settings. Any change to the prompt, retrieval or model therefore
misses the recording and fails loudly, instead of silently replaying a stale answer.
"""

import hashlib
import json
import threading
from pathlib import Path
from typing import Any

from sample_app.llm import ChatResult, Provider

RECORD_HINT = "re-record with `make gate-record` (needs LLM and judge API keys)"


class RecordingMissing(LookupError):
    pass


def request_key(
    model: str,
    messages: list[dict[str, str]],
    *,
    temperature: float,
    max_tokens: int,
    extra: dict[str, Any] | None,
) -> str:
    material = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "extra": extra or {},
    }
    canonical = json.dumps(material, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


class RecordingProvider:
    """Wraps a provider and appends every response to a JSONL file, labelled with `source`
    (where the response came from, e.g. "live 2026-12-10")."""

    def __init__(self, inner: Provider, path: Path, source: str = "live") -> None:
        self.inner = inner
        self.path = path
        self.source = source
        self._lock = threading.Lock()

    def chat(
        self,
        model: str,
        messages: list[dict[str, str]],
        *,
        temperature: float,
        max_tokens: int,
        extra: dict[str, Any] | None = None,
    ) -> ChatResult:
        result = self.inner.chat(
            model, messages, temperature=temperature, max_tokens=max_tokens, extra=extra
        )
        key = request_key(
            model, messages, temperature=temperature, max_tokens=max_tokens, extra=extra
        )
        row = {
            "key": key,
            "model": model,
            "served_model": result.model,
            "text": result.text,
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
            "source": self.source,
        }
        with self._lock, self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        return result

    def close(self) -> None:
        close = getattr(self.inner, "close", None)
        if close is not None:
            close()


class ReplayProvider:
    """Answers from a recording; a request that was never recorded raises `RecordingMissing`."""

    def __init__(self, path: Path) -> None:
        if not path.is_file():
            raise RecordingMissing(f"no recordings at {path}; {RECORD_HINT}")
        self.path = path
        self._rows: dict[str, dict[str, Any]] = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                self._rows[row["key"]] = row  # a re-recorded request: the last one wins

    def __len__(self) -> int:
        return len(self._rows)

    def chat(
        self,
        model: str,
        messages: list[dict[str, str]],
        *,
        temperature: float,
        max_tokens: int,
        extra: dict[str, Any] | None = None,
    ) -> ChatResult:
        key = request_key(
            model, messages, temperature=temperature, max_tokens=max_tokens, extra=extra
        )
        row = self._rows.get(key)
        if row is None:
            raise RecordingMissing(
                f"no recorded response for this {model} request (key {key[:12]}): the prompt, "
                f"retrieved context, model or sampling settings changed since recording; "
                f"{RECORD_HINT}"
            )
        return ChatResult(
            row["text"], row["served_model"], row["prompt_tokens"], row["completion_tokens"]
        )

    def close(self) -> None:
        pass
