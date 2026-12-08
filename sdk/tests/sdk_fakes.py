"""Test doubles for the SDK exporter."""

import json
import threading
from typing import Any

from evalforge._exporter import SendResult


class FakeSender:
    """Captures batches instead of sending them; scripted results per call."""

    def __init__(self, results: list[SendResult] | None = None) -> None:
        self.results = list(results or [])
        self.batches: list[dict[str, Any]] = []
        self.calls = 0
        self._lock = threading.Lock()

    def __call__(self, body: bytes) -> SendResult:
        with self._lock:
            self.calls += 1
            result = self.results.pop(0) if self.results else SendResult.OK
            if result is SendResult.OK:
                self.batches.append(json.loads(body))
            return result

    @property
    def traces(self) -> list[dict[str, Any]]:
        return [t for b in self.batches for t in b["traces"]]

    @property
    def spans(self) -> list[dict[str, Any]]:
        return [s for b in self.batches for s in b["spans"]]
