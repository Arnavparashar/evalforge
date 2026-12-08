"""Turn arbitrary Python values into JSON-safe data without ever raising."""

import dataclasses
import math
import uuid
from datetime import date, datetime
from typing import Any

MAX_DEPTH = 8
MAX_STR = 50_000
MAX_ITEMS = 1_000


def _truncate(s: str) -> str:
    s = s.replace("\x00", "")  # Postgres JSONB can't store NUL
    return s if len(s) <= MAX_STR else s[:MAX_STR] + f"…[truncated {len(s) - MAX_STR} chars]"


def to_jsonable(value: Any, _depth: int = 0) -> Any:
    try:
        if value is None or isinstance(value, bool | int):
            return value
        if isinstance(value, float):
            return value if math.isfinite(value) else None
        if isinstance(value, str):
            return _truncate(value)
        if _depth >= MAX_DEPTH:
            return _truncate(repr(value))
        if isinstance(value, dict):
            items = list(value.items())[:MAX_ITEMS]
            return {_truncate(str(k)): to_jsonable(v, _depth + 1) for k, v in items}
        if isinstance(value, list | tuple | set | frozenset):
            return [to_jsonable(v, _depth + 1) for v in list(value)[:MAX_ITEMS]]
        if isinstance(value, datetime | date):
            return value.isoformat()
        if isinstance(value, uuid.UUID):
            return str(value)
        if isinstance(value, bytes | bytearray):
            return f"<{len(value)} bytes>"
        if hasattr(value, "model_dump"):  # pydantic v2
            return to_jsonable(value.model_dump(mode="json"), _depth + 1)
        if dataclasses.is_dataclass(value) and not isinstance(value, type):
            return to_jsonable(dataclasses.asdict(value), _depth + 1)
        return _truncate(repr(value))
    except Exception:
        return "<unserializable>"
