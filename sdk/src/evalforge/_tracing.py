"""Tracing API: `trace()` / `span()` context managers and the `@observe` decorator.

The active trace and span live in contextvars, so nesting works across sync and async code in
the same task. Every SDK operation is wrapped so that an internal failure degrades to "not
recorded" — it never changes what the host function returns or raises.
"""

import functools
import inspect
import logging
import os
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, ParamSpec, TypeVar, overload

from evalforge._exporter import Exporter
from evalforge._serialize import to_jsonable

log = logging.getLogger("evalforge")

SpanKind = Literal["span", "llm", "retrieval", "tool", "embedding"]
MAX_ERROR = 4_000


@dataclass
class Observation:
    """A trace (``kind == "trace"``) or a span. Returned by the context managers."""

    name: str
    kind: str
    id: uuid.UUID = field(default_factory=uuid.uuid4)
    trace_id: uuid.UUID | None = None
    parent_span_id: uuid.UUID | None = None
    input: Any = None
    output: Any = None
    metadata: dict[str, Any] = field(default_factory=dict)
    model: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cost_usd: float | None = None
    retry_wait_ms: int | None = None
    status: str = "ok"
    error: str | None = None
    start_time: datetime = field(default_factory=lambda: datetime.now(UTC))
    _t0: float = field(default_factory=time.perf_counter)

    def update(
        self,
        *,
        output: Any = ...,
        metadata: dict[str, Any] | None = None,
        model: str | None = None,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        cost_usd: float | None = None,
        retry_wait_ms: float | None = None,
    ) -> None:
        """Attach results to the observation. Never raises.

        ``retry_wait_ms`` is time inside the span spent waiting on rate limits or retry
        backoff, so the platform can report model latency separately from throttling.
        """
        try:
            if output is not ...:
                self.output = to_jsonable(output)
            if metadata:
                self.metadata.update(to_jsonable(metadata))
            if model is not None:
                self.model = str(model)
            if prompt_tokens is not None:
                self.prompt_tokens = int(prompt_tokens)
            if completion_tokens is not None:
                self.completion_tokens = int(completion_tokens)
            if cost_usd is not None:
                self.cost_usd = float(cost_usd)
            if retry_wait_ms is not None:
                self.retry_wait_ms = max(0, round(retry_wait_ms))
        except Exception:
            log.debug("evalforge: update() ignored bad value", exc_info=True)

    def _record(self, end_time: datetime) -> tuple[str, dict[str, Any]]:
        common: dict[str, Any] = {
            "id": str(self.id),
            "name": self.name[:200] or "unnamed",
            "input": self.input,
            "output": self.output,
            "metadata": self.metadata,
            "start_time": self.start_time.isoformat(),
            "end_time": end_time.isoformat(),
            "status": self.status,
            "error": self.error,
        }
        if self.kind == "trace":
            return "trace", common
        return "span", {
            **common,
            "trace_id": str(self.trace_id),
            "parent_span_id": str(self.parent_span_id) if self.parent_span_id else None,
            "kind": self.kind,
            "model": self.model,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "cost_usd": self.cost_usd,
            "retry_wait_ms": self.retry_wait_ms,
        }


class _NoopObservation(Observation):
    def update(self, **_: Any) -> None:  # type: ignore[override]
        pass


_current_trace: ContextVar[Observation | None] = ContextVar("evalforge_trace", default=None)
_current_span: ContextVar[Observation | None] = ContextVar("evalforge_span", default=None)


# ---- client ------------------------------------------------------------------------------


class _Client:
    def __init__(self, exporter: Exporter | None, shutdown_timeout_s: float | None = None) -> None:
        self.exporter = exporter  # None = disabled (no API key): record nothing
        self.shutdown_timeout_s = shutdown_timeout_s

    def emit(self, obs: Observation, end_time: datetime) -> None:
        if self.exporter is not None:
            kind, record = obs._record(end_time)
            self.exporter.enqueue(kind, record)


_client: _Client | None = None
_client_lock = threading.Lock()


def init(
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    enabled: bool = True,
    shutdown_timeout_s: float | None = None,
    **exporter_options: Any,
) -> None:
    """Configure the SDK. Optional: without it, settings come from environment variables.

    - ``api_key``: defaults to ``EVALFORGE_API_KEY``. Without a key the SDK records nothing.
    - ``base_url``: defaults to ``EVALFORGE_BASE_URL`` or ``http://localhost:8000``.
    - ``shutdown_timeout_s``: how long the exit hook waits to deliver buffered records;
      defaults to ``EVALFORGE_SHUTDOWN_TIMEOUT_S`` or 5 seconds.
    - ``exporter_options``: ``max_queue``, ``batch_size``, ``flush_interval``, ``timeout``,
      ``backoff_base``, ``backoff_max`` (see ``Exporter``).
    """
    global _client
    with _client_lock:
        old, _client = _client, _build_client(api_key, base_url, enabled, exporter_options)
        _client.shutdown_timeout_s = shutdown_timeout_s
    if old is not None and old.exporter is not None:
        old.exporter.shutdown(0)


def _build_client(
    api_key: str | None, base_url: str | None, enabled: bool, options: dict[str, Any]
) -> _Client:
    key = api_key or os.environ.get("EVALFORGE_API_KEY")
    if not enabled:
        return _Client(None)
    if not key:
        log.warning("evalforge: EVALFORGE_API_KEY is not set; tracing is disabled")
        return _Client(None)
    url = base_url or os.environ.get("EVALFORGE_BASE_URL") or "http://localhost:8000"
    return _Client(Exporter(url, key, **options))


def _get_client() -> _Client:
    global _client
    if _client is None:
        with _client_lock:
            if _client is None:
                _client = _build_client(None, None, True, {})
    return _client


DEFAULT_SHUTDOWN_TIMEOUT_S = 5.0
SHUTDOWN_TIMEOUT_ENV = "EVALFORGE_SHUTDOWN_TIMEOUT_S"


def flush(timeout_s: float = 5.0) -> bool:
    """Block until every buffered record is sent, or until ``timeout_s`` seconds pass.

    Returns True if the buffer was fully delivered. Call it at the end of short-lived scripts,
    jobs and serverless handlers. Never raises.
    """
    try:
        exporter = _get_client().exporter
        return True if exporter is None else exporter.flush(timeout_s)
    except Exception:
        return False


def _shutdown_timeout_s() -> float:
    if _client is not None and _client.shutdown_timeout_s is not None:
        return _client.shutdown_timeout_s
    raw = os.environ.get(SHUTDOWN_TIMEOUT_ENV)
    if raw is None:
        return DEFAULT_SHUTDOWN_TIMEOUT_S
    try:
        return max(0.0, float(raw))
    except ValueError:
        log.warning(
            "evalforge: invalid %s=%r; using %ss",
            SHUTDOWN_TIMEOUT_ENV,
            raw,
            DEFAULT_SHUTDOWN_TIMEOUT_S,
        )
        return DEFAULT_SHUTDOWN_TIMEOUT_S


def shutdown(timeout_s: float | None = None) -> None:
    """Flush (waiting at most ``timeout_s``) and stop the exporter. Runs automatically at exit.

    The default wait comes from ``init(shutdown_timeout_s=...)``, else the
    ``EVALFORGE_SHUTDOWN_TIMEOUT_S`` environment variable, else 5 seconds.
    """
    try:
        exporter = _client.exporter if _client else None
        if exporter is not None:
            exporter.shutdown(_shutdown_timeout_s() if timeout_s is None else timeout_s)
    except Exception:
        pass


def exporter_stats() -> dict[str, int]:
    exporter = _get_client().exporter
    if exporter is None:
        return {"sent": 0, "dropped": 0, "pending": 0}
    return {"sent": exporter.sent, "dropped": exporter.dropped, "pending": exporter.pending}


# ---- start/finish ------------------------------------------------------------------------


@dataclass
class _Frame:
    """What one `trace()`/`span()` opened, so it can be closed in reverse order."""

    opened: list[tuple[Observation, ContextVar[Observation | None], Token[Observation | None]]]

    @property
    def handle(self) -> Observation:
        return self.opened[-1][0]


def _start(
    name: str,
    kind: str,
    *,
    input: Any,
    metadata: dict[str, Any] | None,
    model: str | None,
    id: uuid.UUID | str | None,
) -> _Frame | None:
    try:
        obs_id = uuid.UUID(str(id)) if id is not None else uuid.uuid4()
        meta = to_jsonable(metadata) if metadata else {}
        data = to_jsonable(input)
        opened: list[Any] = []
        trace = _current_trace.get()
        if kind == "trace" and trace is not None:
            kind = "span"  # a trace() nested in another trace is recorded as a span
        if trace is None:
            trace_id = obs_id if kind == "trace" else uuid.uuid4()
            trace = Observation(name=name, kind="trace", id=trace_id, input=data)
            if kind == "trace":
                trace.metadata = meta
            opened.append((trace, _current_trace, _current_trace.set(trace)))
            if kind == "trace":
                return _Frame(opened)
        parent = _current_span.get()
        span = Observation(
            name=name,
            kind=kind,
            id=obs_id,
            trace_id=trace.id,
            parent_span_id=parent.id if parent else None,
            input=data,
            metadata=meta,
            model=model,
        )
        opened.append((span, _current_span, _current_span.set(span)))
        return _Frame(opened)
    except Exception:
        log.debug("evalforge: failed to start observation", exc_info=True)
        return None


def _finish(frame: _Frame | None, exc: BaseException | None) -> None:
    if frame is None:
        return
    for obs, var, token in reversed(frame.opened):
        try:
            end = obs.start_time + timedelta(seconds=time.perf_counter() - obs._t0)
            if exc is not None:
                obs.status = "error"
                obs.error = f"{type(exc).__name__}: {exc}"[:MAX_ERROR]
            if obs.kind == "trace" and obs is not frame.handle and obs.output is None:
                obs.output = frame.handle.output  # implicit trace mirrors its only span
            _get_client().emit(obs, end)
        except Exception:
            log.debug("evalforge: failed to record observation", exc_info=True)
        finally:
            try:
                var.reset(token)
            except ValueError:  # finished in a different context than it started
                var.set(None)


# ---- public context managers ------------------------------------------------------------


@contextmanager
def trace(
    name: str,
    *,
    input: Any = None,
    metadata: dict[str, Any] | None = None,
    id: uuid.UUID | str | None = None,
) -> Iterator[Observation]:
    """Record a trace (one end-to-end request). Nested inside another trace, records a span.

    ``id`` lets the caller supply the trace ID (e.g. to make re-sends idempotent).
    """
    frame = _start(name, "trace", input=input, metadata=metadata, model=None, id=id)
    handle = frame.handle if frame else _NoopObservation(name=name, kind="trace")
    try:
        yield handle
    except BaseException as exc:
        _finish(frame, exc)
        raise
    _finish(frame, None)


@contextmanager
def span(
    name: str,
    *,
    kind: SpanKind = "span",
    input: Any = None,
    model: str | None = None,
    metadata: dict[str, Any] | None = None,
    id: uuid.UUID | str | None = None,
) -> Iterator[Observation]:
    """Record a span (one step) under the current trace; starts a trace if there is none."""
    frame = _start(name, kind, input=input, metadata=metadata, model=model, id=id)
    handle = frame.handle if frame else _NoopObservation(name=name, kind=kind)
    try:
        yield handle
    except BaseException as exc:
        _finish(frame, exc)
        raise
    _finish(frame, None)


def current() -> Observation:
    """The innermost active span (or trace). A no-op object if nothing is active."""
    return _current_span.get() or _current_trace.get() or _NoopObservation(name="", kind="span")


# ---- decorator ---------------------------------------------------------------------------

P = ParamSpec("P")
R = TypeVar("R")


def _bound_input(fn: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
    try:
        bound = inspect.signature(fn).bind_partial(*args, **kwargs)
        return {k: v for k, v in bound.arguments.items() if k not in ("self", "cls")}
    except Exception:
        return None


@overload
def observe(fn: Callable[P, R], /) -> Callable[P, R]: ...
@overload
def observe(
    *,
    name: str | None = None,
    kind: SpanKind | Literal["trace"] | None = None,
    capture_input: bool = True,
    capture_output: bool = True,
) -> Callable[[Callable[P, R]], Callable[P, R]]: ...


def observe(
    fn: Callable[P, R] | None = None,
    /,
    *,
    name: str | None = None,
    kind: SpanKind | Literal["trace"] | None = None,
    capture_input: bool = True,
    capture_output: bool = True,
) -> Any:
    """Decorator recording a call: as a trace if none is active, otherwise as a span.

    Works on sync and async functions. Arguments become ``input`` and the return value
    becomes ``output``; an exception is recorded and re-raised unchanged.
    """

    def decorate(func: Callable[P, R]) -> Callable[P, R]:
        label = name or func.__qualname__

        def open_frame(args: tuple[Any, ...], kwargs: dict[str, Any]) -> _Frame | None:
            k = kind or ("trace" if _current_trace.get() is None else "span")
            data = _bound_input(func, args, kwargs) if capture_input else None
            return _start(label, k, input=data, metadata=None, model=None, id=None)

        def record_output(frame: _Frame | None, result: Any) -> None:
            if frame is not None and capture_output:
                frame.handle.update(output=result)

        if inspect.iscoroutinefunction(func):

            @functools.wraps(func)
            async def async_wrapper(*args: P.args, **kwargs: P.kwargs) -> Any:
                frame = open_frame(args, kwargs)
                try:
                    result = await func(*args, **kwargs)  # type: ignore[misc]
                except BaseException as exc:
                    _finish(frame, exc)
                    raise
                record_output(frame, result)
                _finish(frame, None)
                return result

            return async_wrapper  # type: ignore[return-value]

        @functools.wraps(func)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            frame = open_frame(args, kwargs)
            try:
                result = func(*args, **kwargs)
            except BaseException as exc:
                _finish(frame, exc)
                raise
            record_output(frame, result)
            _finish(frame, None)
            return result

        return wrapper

    return decorate(fn) if fn is not None else decorate
