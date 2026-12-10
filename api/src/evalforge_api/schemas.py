"""Pydantic models for the HTTP API: ingestion payloads and read responses."""

import math
import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

MAX_BATCH_ITEMS = 1000

SpanKind = Literal["span", "llm", "retrieval", "tool", "embedding"]
Status = Literal["ok", "error"]
Name = Annotated[str, Field(min_length=1, max_length=200)]


def clean_json(value: Any) -> Any:
    """Make arbitrary JSON storable in Postgres JSONB.

    JSONB rejects NUL characters and non-finite numbers; strip/null them rather than failing
    the whole batch later in the worker.
    """
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {clean_json(k): clean_json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [clean_json(v) for v in value]
    return value


class _Observation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    name: Name
    input: Any = None
    output: Any = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    start_time: AwareDatetime
    end_time: AwareDatetime | None = None
    status: Status = "ok"
    error: Annotated[str, Field(max_length=10_000)] | None = None

    @field_validator("input", "output", "metadata", "name", "error")
    @classmethod
    def _clean(cls, v: Any) -> Any:
        return clean_json(v)


class TraceIn(_Observation):
    pass


class SpanIn(_Observation):
    trace_id: uuid.UUID
    parent_span_id: uuid.UUID | None = None
    kind: SpanKind = "span"
    model: Annotated[str, Field(max_length=200)] | None = None
    prompt_tokens: Annotated[int, Field(ge=0)] | None = None
    completion_tokens: Annotated[int, Field(ge=0)] | None = None
    cost_usd: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None = None
    retry_wait_ms: Annotated[int, Field(ge=0)] | None = None


class IngestBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    traces: list[TraceIn] = Field(default_factory=list)
    spans: list[SpanIn] = Field(default_factory=list)

    @model_validator(mode="after")
    def _size(self) -> "IngestBatch":
        n = len(self.traces) + len(self.spans)
        if n == 0:
            raise ValueError("batch is empty")
        if n > MAX_BATCH_ITEMS:
            raise ValueError(f"batch has {n} items; the limit is {MAX_BATCH_ITEMS}")
        return self


class IngestAccepted(BaseModel):
    traces: int
    spans: int


# ---- read models -------------------------------------------------------------------------


class Page[T](BaseModel):
    items: list[T]
    page: int
    limit: int
    total: int


class ProjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    created_at: datetime


class TraceSummary(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    name: str
    start_time: datetime
    end_time: datetime | None
    latency_ms: float | None
    status: Status
    error: str | None
    span_count: int
    total_tokens: int
    cost_usd: float


class SpanOut(BaseModel):
    id: uuid.UUID
    trace_id: uuid.UUID
    parent_span_id: uuid.UUID | None
    name: str
    kind: str
    input: Any
    output: Any
    metadata: dict[str, Any] | None
    model: str | None
    prompt_tokens: int | None
    completion_tokens: int | None
    cost_usd: float | None
    start_time: datetime
    end_time: datetime | None
    latency_ms: float | None
    retry_wait_ms: int | None
    # latency_ms minus retry/rate-limit waits: what to compare across versions.
    model_latency_ms: float | None
    status: Status
    error: str | None


class TraceDetail(TraceSummary):
    input: Any
    output: Any
    metadata: dict[str, Any] | None
    spans: list[SpanOut]


def latency_ms(start: datetime, end: datetime | None) -> float | None:
    return None if end is None else (end - start).total_seconds() * 1000


def model_latency_ms(start: datetime, end: datetime | None, retry_wait: int | None) -> float | None:
    total = latency_ms(start, end)
    return None if total is None else max(0.0, total - (retry_wait or 0))
