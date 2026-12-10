"""Per-provider request-rate limiting shared by every experiment running in this worker."""

import threading
import time
from collections.abc import Callable
from urllib.parse import urlparse


class ThreadRateLimiter:
    """Spaces requests at least 60/rpm seconds apart. Thread-safe (targets run in threads)."""

    def __init__(
        self,
        rpm: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.interval_s = 60.0 / rpm
        self._clock, self._sleep = clock, sleep
        self._next = float("-inf")
        self._lock = threading.Lock()

    def acquire(self) -> float:
        with self._lock:
            # Reserve the next slot, then sleep outside the lock so other threads queue up
            # behind it instead of serialising on the lock.
            now = self._clock()
            slot = max(now, self._next)
            self._next = slot + self.interval_s
        wait = slot - now
        if wait > 0:
            self._sleep(wait)
        return wait


class ProviderLimits:
    """One limiter per provider key, from a `{key: rpm}` map.

    Keys are `host/model` (most specific) or `host`; e.g. Groq limits tokens per minute per
    model, so `api.groq.com/allam-2-7b` can get its own budget. Unknown providers are unlimited
    (the client still backs off on 429).
    """

    def __init__(self, rpm: dict[str, float]) -> None:
        self._rpm = rpm
        self._limiters: dict[str, ThreadRateLimiter] = {}
        self._lock = threading.Lock()

    def for_model(self, base_url: str, model: str) -> ThreadRateLimiter | None:
        host = urlparse(base_url).hostname or base_url
        for key in (f"{host}/{model}", host):
            if key in self._rpm:
                with self._lock:
                    if key not in self._limiters:
                        self._limiters[key] = ThreadRateLimiter(self._rpm[key])
                    return self._limiters[key]
        return None
