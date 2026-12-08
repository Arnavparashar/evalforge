"""Evalforge SDK: record traces and spans from an LLM application.

    import evalforge

    @evalforge.observe
    def answer(question: str) -> str:
        with evalforge.span("llm", kind="llm", model="gpt-4o-mini") as s:
            text = call_model(question)
            s.update(output=text, prompt_tokens=12, completion_tokens=30, cost_usd=0.00002)
        return text

Configuration comes from ``EVALFORGE_API_KEY``, ``EVALFORGE_BASE_URL`` and
``EVALFORGE_SHUTDOWN_TIMEOUT_S`` (or ``init()``). Use ``flush(timeout_s)`` before a
short-lived process exits, and ``ContextThreadPoolExecutor`` / ``submit`` / ``wrap`` to keep
spans nested when work moves to threads.
Export runs on a background thread; the SDK never raises into, or blocks, your code.
"""

import atexit

from evalforge._threads import ContextThreadPoolExecutor, submit, wrap
from evalforge._tracing import (
    Observation,
    current,
    exporter_stats,
    flush,
    init,
    observe,
    shutdown,
    span,
    trace,
)
from evalforge._version import __version__

__all__ = [
    "ContextThreadPoolExecutor",
    "Observation",
    "__version__",
    "current",
    "exporter_stats",
    "flush",
    "init",
    "observe",
    "shutdown",
    "span",
    "submit",
    "trace",
    "wrap",
]

# At interpreter exit, deliver what's buffered, waiting at most the configured shutdown timeout.
atexit.register(shutdown)
