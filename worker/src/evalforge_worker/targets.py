"""Targets: the application under test, as something the experiment runner can call.

A target turns one dataset item input into an output plus usage. `run` is synchronous
(application code usually is) and is called from a worker thread.
"""

import os
import time
from dataclasses import dataclass
from typing import Any, Protocol

from evalforge_worker.limits import ProviderLimits


@dataclass(frozen=True)
class TargetResult:
    output: Any
    model: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cost_usd: float | None = None
    retry_wait_ms: float = 0.0


class Target(Protocol):
    models: set[str]  # LLMs the target calls, for the judge model-family guard

    def run(self, input: Any) -> TargetResult: ...


class TargetError(ValueError):
    pass


# Committed next to the sample app's dataset; written by `make gate-record`.
RECORDINGS_FILE = "recordings.jsonl"


class EchoTarget:
    """Deterministic stand-in used by tests: answers from `config["answers"]` (keyed by the
    input's `question`) or echoes the input. Optional `delay_s` simulates model latency and
    `fail_times` makes each input fail that many times first (to exercise retries)."""

    def __init__(self, config: dict[str, Any]) -> None:
        self.answers: dict[str, Any] = config.get("answers", {})
        self.delay_s = float(config.get("delay_s", 0))
        self.fail_times = int(config.get("fail_times", 0))
        self.calls: dict[str, int] = {}
        self.models: set[str] = set()

    def run(self, input: Any) -> TargetResult:
        key = input.get("question") if isinstance(input, dict) else str(input)
        self.calls[key] = self.calls.get(key, 0) + 1
        if self.delay_s:
            time.sleep(self.delay_s)
        if self.calls[key] <= self.fail_times:
            raise RuntimeError(f"simulated failure {self.calls[key]} for {key!r}")
        return TargetResult(output=self.answers.get(key, key), model="echo")


class SampleAppTarget:
    """The Phase 2 RAG app; config `{"version": "A"|"B"|"C"}`. LLM calls go through the
    worker's per-provider limiters.

    `{"replay": true}` answers from the committed recordings instead (no network, no key):
    the CI eval gate. The recording file is fixed by the deployment, never by the caller.
    """

    def __init__(self, config: dict[str, Any], limits: ProviderLimits) -> None:
        from sample_app.app import DATA_DIR, RagApp
        from sample_app.llm import OpenAICompatibleClient, Provider
        from sample_app.recording import ReplayProvider
        from sample_app.versions import VERSIONS

        name = str(config.get("version", ""))
        if name not in VERSIONS:
            raise TargetError(f"sample_app: unknown version {name!r}; known: {sorted(VERSIONS)}")
        version = VERSIONS[name]
        self.models = {version.model}
        self.client: Provider
        if config.get("replay"):
            self.client = ReplayProvider(DATA_DIR / RECORDINGS_FILE)
        else:
            base_url = os.environ.get("LLM_BASE_URL", "")
            limiter = limits.for_model(base_url, version.model)
            self.client = OpenAICompatibleClient(rate_limiter=limiter)
        self.app = RagApp(version, self.client)

    def run(self, input: Any) -> TargetResult:
        question = input.get("question") if isinstance(input, dict) else None
        if not isinstance(question, str):
            raise TargetError('sample_app input must be {"question": "..."}')
        a = self.app.answer(question)
        return TargetResult(
            output=a.text,
            model=a.model,
            prompt_tokens=a.prompt_tokens,
            completion_tokens=a.completion_tokens,
            cost_usd=a.cost_usd,
            retry_wait_ms=a.retry_wait_ms,
        )


def build_target(name: str, config: dict[str, Any], limits: ProviderLimits) -> Target:
    if name == "echo":
        return EchoTarget(config)
    if name == "sample_app":
        return SampleAppTarget(config, limits)
    raise TargetError(f"unknown target {name!r}")
