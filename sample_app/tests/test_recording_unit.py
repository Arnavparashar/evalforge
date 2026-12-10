"""Record/replay provider: the CI eval gate runs on recorded LLM responses."""

from pathlib import Path
from typing import Any

import pytest

from sample_app.llm import ChatResult
from sample_app.recording import RecordingMissing, RecordingProvider, ReplayProvider, request_key

MSGS = [{"role": "system", "content": "be brief"}, {"role": "user", "content": "Q?"}]
ARGS: dict[str, Any] = {"temperature": 0.0, "max_tokens": 64, "extra": {"seed": 0}}


class FakeLive:
    def __init__(self) -> None:
        self.calls = 0
        self.closed = False

    def chat(self, model: str, messages: list[dict[str, str]], **kw: Any) -> ChatResult:
        self.calls += 1
        return ChatResult(f"answer {self.calls}", f"{model}-served", 40, 3, retry_wait_ms=250)

    def close(self) -> None:
        self.closed = True


def test_request_key_covers_every_input_that_changes_the_answer() -> None:
    base = request_key("m", MSGS, **ARGS)
    assert base == request_key("m", [dict(m) for m in MSGS], **ARGS)  # stable
    changed = [
        request_key("other", MSGS, **ARGS),
        request_key("m", [MSGS[0], {"role": "user", "content": "Q2?"}], **ARGS),
        request_key("m", MSGS, **(ARGS | {"temperature": 0.7})),
        request_key("m", MSGS, **(ARGS | {"max_tokens": 65})),
        request_key("m", MSGS, **(ARGS | {"extra": {"seed": 1}})),
    ]
    assert base not in changed and len(set(changed)) == len(changed)


def test_recorded_responses_replay_without_the_live_provider(tmp_path: Path) -> None:
    path = tmp_path / "rec.jsonl"
    live = FakeLive()
    rec = RecordingProvider(live, path)
    first = rec.chat("m", MSGS, **ARGS)
    rec.chat("m", [MSGS[0], {"role": "user", "content": "other"}], **ARGS)
    rec.close()
    assert live.calls == 2 and live.closed

    replay = ReplayProvider(path)
    assert len(replay) == 2
    again = replay.chat("m", MSGS, **ARGS)
    assert (again.text, again.model, again.prompt_tokens, again.completion_tokens) == (
        first.text,
        first.model,
        first.prompt_tokens,
        first.completion_tokens,
    )
    assert again.retry_wait_ms == 0  # replay never waits
    assert live.calls == 2  # replay made no live call


def test_a_changed_request_misses_loudly(tmp_path: Path) -> None:
    path = tmp_path / "rec.jsonl"
    RecordingProvider(FakeLive(), path).chat("m", MSGS, **ARGS)
    replay = ReplayProvider(path)
    with pytest.raises(RecordingMissing, match="re-record"):
        replay.chat("m", [MSGS[0], {"role": "user", "content": "a new prompt"}], **ARGS)
    with pytest.raises(RecordingMissing, match="no recordings"):
        ReplayProvider(tmp_path / "absent.jsonl")
