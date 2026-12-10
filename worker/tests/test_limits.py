import threading

from evalforge_worker.limits import ProviderLimits, ThreadRateLimiter


def test_thread_limiter_spaces_requests() -> None:
    now = [0.0]
    lock = threading.Lock()

    def sleep(s: float) -> None:
        with lock:
            now[0] += s

    limiter = ThreadRateLimiter(rpm=30, clock=lambda: now[0], sleep=sleep)  # one per 2 s
    assert [limiter.acquire() for _ in range(3)] == [0.0, 2.0, 2.0]


def test_provider_limits_prefer_model_specific_keys() -> None:
    limits = ProviderLimits({"api.groq.com/allam-2-7b": 7, "api.groq.com": 20})
    allam = limits.for_model("https://api.groq.com/openai/v1", "allam-2-7b")
    other = limits.for_model("https://api.groq.com/openai/v1", "openai/gpt-oss-20b")
    assert allam is not None and other is not None
    assert (allam.interval_s, other.interval_s) == (60 / 7, 3.0)
    assert limits.for_model("https://api.groq.com/openai/v1", "allam-2-7b") is allam  # shared
    assert limits.for_model("http://localhost:11434/v1", "llama3") is None  # unlimited
