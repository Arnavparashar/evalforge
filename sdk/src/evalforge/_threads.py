"""Carry the active trace/span into worker threads.

Python copies contextvars into asyncio tasks automatically, but not into threads: work handed
to a thread pool would otherwise start a brand-new trace. These helpers snapshot the caller's
context at submit time, so spans opened in the worker nest under the span that submitted them.

    with evalforge.span("fan-out"):
        with evalforge.ContextThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(score_one, items))  # each call nests under "fan-out"
"""

import contextvars
import functools
from collections.abc import Callable
from concurrent.futures import Executor, Future, ThreadPoolExecutor
from typing import ParamSpec, TypeVar

P = ParamSpec("P")
R = TypeVar("R")


def submit(
    executor: Executor, fn: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs
) -> Future[R]:
    """``executor.submit(fn, ...)``, but ``fn`` runs inside the caller's current context."""
    ctx = contextvars.copy_context()
    return executor.submit(ctx.run, fn, *args, **kwargs)


def wrap(fn: Callable[P, R]) -> Callable[P, R]:
    """Bind ``fn`` to the context active *now* (e.g. for ``threading.Thread(target=...)``).

    Each call runs in its own copy of that context, so the wrapped function may be called
    from several threads at once.
    """
    ctx = contextvars.copy_context()

    @functools.wraps(fn)
    def run(*args: P.args, **kwargs: P.kwargs) -> R:
        return ctx.copy().run(fn, *args, **kwargs)

    return run


class ContextThreadPoolExecutor(ThreadPoolExecutor):
    """Drop-in ``ThreadPoolExecutor`` whose ``submit`` (and so ``map``) propagates context."""

    def submit(self, fn, /, *args, **kwargs):  # type: ignore[no-untyped-def, override]
        ctx = contextvars.copy_context()
        return super().submit(ctx.run, fn, *args, **kwargs)
