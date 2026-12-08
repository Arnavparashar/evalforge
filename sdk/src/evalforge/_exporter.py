"""Background export of trace/span records.

Guarantees to the host application:
- `enqueue` is O(1), takes a lock for microseconds, never does I/O and never raises;
- memory is bounded: at most `max_queue` records are buffered, and when full the *oldest*
  record is dropped (with a rate-limited warning);
- HTTP happens on one daemon thread; failed batches are retried with exponential backoff and
  jitter, and go back to the front of the queue so ordering and the bound are preserved.
"""

import json
import logging
import random
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable
from enum import Enum
from typing import Any

from evalforge._version import __version__

log = logging.getLogger("evalforge")

Record = tuple[str, dict[str, Any]]  # ("trace" | "span", payload)


class SendResult(Enum):
    OK = "ok"
    RETRY = "retry"  # transient: network error, timeout, 408, 429, 5xx
    DROP = "drop"  # permanent: other 4xx (bad key, invalid payload)


Sender = Callable[[bytes], SendResult]


class Exporter:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        max_queue: int = 10_000,
        batch_size: int = 100,
        flush_interval: float = 1.0,
        timeout: float = 5.0,
        backoff_base: float = 0.5,
        backoff_max: float = 30.0,
        warn_interval: float = 30.0,
        sender: Sender | None = None,
    ) -> None:
        self._url = base_url.rstrip("/") + "/v1/ingest"
        self._api_key = api_key
        self._max_queue = max(1, max_queue)
        self._batch_size = max(1, batch_size)
        self._flush_interval = flush_interval
        self._timeout = timeout
        self._backoff_base = backoff_base
        self._backoff_max = backoff_max
        self._warn_interval = warn_interval
        self._send = sender or self._http_send

        self._queue: deque[Record] = deque()
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._in_flight = 0
        self._failures = 0  # consecutive failed sends, drives the backoff
        self._last_warn: dict[str, float] = {}
        self._thread: threading.Thread | None = None

        self.dropped = 0  # records discarded because the queue was full or rejected
        self.sent = 0  # records accepted by the API

    # ---- host-facing API (must never raise or block) -----------------------------------

    def enqueue(self, kind: str, record: dict[str, Any]) -> None:
        try:
            dropped = False
            with self._lock:
                if len(self._queue) >= self._max_queue:
                    self._queue.popleft()
                    self.dropped += 1
                    dropped = True
                self._queue.append((kind, record))
                size = len(self._queue)
                self._ensure_thread()
            if dropped:
                self._warn(
                    "queue_full",
                    f"evalforge: export queue full ({self._max_queue}); dropping oldest records "
                    f"(dropped so far: {self.dropped})",
                )
            if size >= self._batch_size:
                self._wake.set()
        except Exception:  # pragma: no cover - defensive
            pass

    def flush(self, timeout: float = 5.0) -> bool:
        """Wait up to `timeout` seconds for buffered records to be sent. True if all were."""
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            with self._lock:
                if not self._queue and self._in_flight == 0:
                    return True
            if time.monotonic() >= deadline:
                return False
            self._wake.set()
            time.sleep(0.01)

    def shutdown(self, timeout: float = 1.0) -> None:
        try:
            self.flush(timeout)
        finally:
            self._stop.set()
            self._wake.set()

    @property
    def pending(self) -> int:
        with self._lock:
            return len(self._queue) + self._in_flight

    # ---- background thread ---------------------------------------------------------------

    def _ensure_thread(self) -> None:  # caller holds the lock
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, name="evalforge-export", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(self._flush_interval)
            self._wake.clear()
            try:
                self._drain()
            except Exception:  # pragma: no cover - keep the thread alive no matter what
                log.debug("evalforge: export loop error", exc_info=True)

    def _drain(self) -> None:
        while not self._stop.is_set():
            with self._lock:
                n = min(self._batch_size, len(self._queue))
                batch = [self._queue.popleft() for _ in range(n)]
                self._in_flight = n
            if not batch:
                return
            result = self._safe_send(batch)
            if result is SendResult.RETRY:
                self._requeue(batch)
                self._failures += 1
                delay = min(self._backoff_max, self._backoff_base * 2 ** (self._failures - 1))
                delay *= random.uniform(0.5, 1.0)  # jitter: avoid synchronized retries
                self._stop.wait(delay)  # interruptible by shutdown
                return
            with self._lock:
                self._in_flight = 0
                if result is SendResult.OK:
                    self.sent += len(batch)
                else:
                    self.dropped += len(batch)
            self._failures = 0

    def _requeue(self, batch: list[Record]) -> None:
        with self._lock:
            combined = batch + list(self._queue)
            overflow = len(combined) - self._max_queue
            if overflow > 0:
                combined = combined[overflow:]  # drop oldest
                self.dropped += overflow
            self._queue = deque(combined)
            self._in_flight = 0

    def _safe_send(self, batch: list[Record]) -> SendResult:
        try:
            body = json.dumps(
                {
                    "traces": [r for k, r in batch if k == "trace"],
                    "spans": [r for k, r in batch if k == "span"],
                },
                allow_nan=False,
            ).encode()
        except Exception as exc:
            self._warn("serialize", f"evalforge: dropping unserializable batch: {exc!r}")
            return SendResult.DROP
        try:
            return self._send(body)
        except Exception as exc:
            self._warn("send", f"evalforge: export failed, will retry: {exc!r}")
            return SendResult.RETRY

    def _http_send(self, body: bytes) -> SendResult:
        req = urllib.request.Request(
            self._url,
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
                "User-Agent": f"evalforge-sdk/{__version__}",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                resp.read()
            return SendResult.OK
        except urllib.error.HTTPError as exc:
            if exc.code in (408, 429) or exc.code >= 500:
                self._warn("http_retry", f"evalforge: API returned {exc.code}; will retry")
                return SendResult.RETRY
            detail = exc.read(300).decode(errors="replace")
            self._warn("http_drop", f"evalforge: API rejected batch ({exc.code}): {detail}")
            return SendResult.DROP
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            self._warn("unreachable", f"evalforge: API unreachable ({exc}); buffering and retrying")
            return SendResult.RETRY

    def _warn(self, key: str, message: str) -> None:
        now = time.monotonic()
        last = self._last_warn.get(key)
        if last is None or now - last >= self._warn_interval:
            self._last_warn[key] = now
            log.warning(message)
