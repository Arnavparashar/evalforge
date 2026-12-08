"""The SDK must never raise into or block the host, whatever the API does."""

import json
import logging
import socket
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from sdk_fakes import FakeSender

import evalforge
from evalforge import _tracing
from evalforge._exporter import Exporter, SendResult


def _closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]  # nothing listens once the socket closes


@pytest.fixture
def slow_server() -> Iterator[tuple[str, list[dict[str, Any]]]]:
    received: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.append(
                {"path": self.path, "auth": self.headers["Authorization"], "body": json.loads(body)}
            )
            time.sleep(1.5)
            self.send_response(202)
            self.end_headers()

        def log_message(self, *_: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", received
    server.shutdown()


def test_instrumented_function_returns_normally_when_api_is_down(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="evalforge")
    _tracing.init(
        api_key="ef_test",
        base_url=f"http://127.0.0.1:{_closed_port()}",
        timeout=0.2,
        flush_interval=0.01,
        backoff_base=0.05,
        backoff_max=0.1,
    )

    @evalforge.observe
    def add(a: int, b: int) -> int:
        with evalforge.span("inner", kind="tool"):
            return a + b

    start = time.perf_counter()
    results = [add(i, 1) for i in range(200)]
    elapsed = time.perf_counter() - start

    assert results == [i + 1 for i in range(200)]
    assert elapsed < 1.0, f"host calls took {elapsed:.2f}s with the API down"
    assert evalforge.flush(timeout_s=0.5) is False  # nothing could be delivered...
    assert evalforge.exporter_stats()["pending"] == 400  # ...but it's all still buffered
    assert any("unreachable" in r.message for r in caplog.records)


def test_slow_api_does_not_block_the_host(slow_server: tuple[str, list[Any]]) -> None:
    url, received = slow_server
    _tracing.init(api_key="ef_test", base_url=url, flush_interval=0.01)

    @evalforge.observe
    def f() -> str:
        return "done"

    f()  # first batch goes out and the server sits on it for 1.5s
    time.sleep(0.1)
    start = time.perf_counter()
    for _ in range(100):
        assert f() == "done"
    assert time.perf_counter() - start < 0.5
    assert evalforge.flush(timeout_s=5)
    assert received[0]["path"] == "/v1/ingest"
    assert received[0]["auth"] == "Bearer ef_test"
    assert set(received[0]["body"]) == {"traces", "spans"}


def test_full_queue_drops_oldest_and_warns(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="evalforge")
    # Huge batch size + long interval: the background thread never drains during the test.
    exp = Exporter("http://x", "ef_test", max_queue=10, batch_size=10_000, flush_interval=60)
    for i in range(25):
        exp.enqueue("trace", {"n": i})

    assert exp.dropped == 15
    assert [r["n"] for _, r in exp._queue] == list(range(15, 25))  # oldest went first
    warnings = [r for r in caplog.records if "queue full" in r.message]
    assert len(warnings) == 1  # rate-limited, not one per dropped record
    exp.shutdown(timeout=0)


def test_failed_batches_are_retried_with_backoff_then_delivered() -> None:
    sender = FakeSender([SendResult.RETRY, SendResult.RETRY])
    exp = Exporter("http://x", "ef_test", flush_interval=0.01, backoff_base=0.05, sender=sender)
    for i in range(5):
        exp.enqueue("trace", {"n": i})

    start = time.perf_counter()
    assert exp.flush(timeout=5)
    # Two failures -> two backoff waits (jittered between 50% and 100% of 0.05s and 0.1s).
    assert time.perf_counter() - start >= 0.075
    assert sender.calls == 3
    assert [t["n"] for t in sender.traces] == [0, 1, 2, 3, 4]  # order preserved
    assert exp.sent == 5 and exp.dropped == 0
    exp.shutdown(timeout=0)


def test_memory_stays_bounded_while_retrying_forever() -> None:
    sender = FakeSender([SendResult.RETRY] * 10_000)
    exp = Exporter(
        "http://x",
        "ef_test",
        max_queue=50,
        batch_size=10,
        flush_interval=0.001,
        backoff_base=0.001,
        backoff_max=0.002,
        sender=sender,
    )
    for i in range(1_000):
        exp.enqueue("trace", {"n": i})
        assert exp.pending <= 50 + 10  # queue bound + one batch in flight
    assert exp.dropped >= 1_000 - 60
    exp.shutdown(timeout=0)


def test_rejected_batch_is_dropped_not_retried(caplog: pytest.LogCaptureFixture) -> None:
    sender = FakeSender([SendResult.DROP])
    exp = Exporter("http://x", "ef_test", flush_interval=0.01, sender=sender)
    for i in range(3):
        exp.enqueue("trace", {"n": i})
    assert exp.flush(timeout=2)
    assert sender.calls == 1
    assert exp.dropped == 3
    exp.shutdown(timeout=0)
