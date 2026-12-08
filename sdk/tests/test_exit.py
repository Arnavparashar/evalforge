"""Short-lived processes: buffered records are delivered at exit, within a bounded wait."""

import json
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from evalforge import _tracing

SCRIPT = """
import evalforge

for i in range(500):
    with evalforge.trace("short-lived", input={"i": i}):
        with evalforge.span("step"):
            pass
# no flush(): the exit hook must deliver everything
"""


@pytest.fixture
def collector() -> Iterator[tuple[str, list[dict]]]:
    traces: list[dict] = []
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            time.sleep(0.02)  # a little latency so the exit hook really has to wait
            with lock:
                traces.extend(body["traces"])
            self.send_response(202)
            self.end_headers()

        def log_message(self, *_: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", traces
    server.shutdown()


def _run(base_url: str, **env: str) -> tuple[subprocess.CompletedProcess[str], float]:
    full_env = {
        **os.environ,
        "EVALFORGE_API_KEY": "ef_test",
        "EVALFORGE_BASE_URL": base_url,
        **env,
    }
    start = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, "-c", SCRIPT], env=full_env, capture_output=True, text=True, timeout=60
    )
    return proc, time.perf_counter() - start


def test_short_lived_script_delivers_all_500_traces_at_exit(
    collector: tuple[str, list[dict]],
) -> None:
    url, traces = collector
    proc, _ = _run(url)
    assert proc.returncode == 0, proc.stderr
    assert len(traces) == 500
    assert len({t["id"] for t in traces}) == 500


def test_exit_wait_is_bounded_by_env_var_when_api_is_down() -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc, elapsed = _run(f"http://127.0.0.1:{port}", EVALFORGE_SHUTDOWN_TIMEOUT_S="1")
    assert proc.returncode == 0, proc.stderr
    assert elapsed < 4, f"exit took {elapsed:.1f}s with a 1s shutdown timeout"
    assert "unreachable" in proc.stderr  # it told the user why data was lost


def test_shutdown_timeout_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EVALFORGE_SHUTDOWN_TIMEOUT_S", raising=False)
    _tracing._client = None
    assert _tracing._shutdown_timeout_s() == 5.0
    monkeypatch.setenv("EVALFORGE_SHUTDOWN_TIMEOUT_S", "2.5")
    assert _tracing._shutdown_timeout_s() == 2.5
    monkeypatch.setenv("EVALFORGE_SHUTDOWN_TIMEOUT_S", "soon")
    assert _tracing._shutdown_timeout_s() == 5.0
    _tracing.init(api_key="ef_test", base_url="http://127.0.0.1:1", shutdown_timeout_s=0.5)
    assert _tracing._shutdown_timeout_s() == 0.5  # init() wins over the env var
