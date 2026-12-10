"""Datasets: named collections of (input, expected_output, metadata) items.

Datasets are versioned copy-on-write: every change writes a complete new immutable version,
so an evaluation pinned to (dataset, version) is reproducible. Items keep a stable
`item_key` across versions.
"""

import csv
import io
import json
import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from evalforge_api.models import Dataset, DatasetItem, DatasetVersion
from evalforge_api.schemas import clean_json

MAX_ITEMS_PER_WRITE = 10_000
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
UploadFormat = Literal["json", "jsonl", "csv"]
WriteMode = Literal["append", "replace"]


class DatasetError(ValueError):
    pass


class ItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input: Any
    expected_output: Any = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("input", "expected_output", "metadata")
    @classmethod
    def _clean(cls, v: Any) -> Any:
        return clean_json(v)


def _validate_items(raw: list[Any]) -> list[ItemIn]:
    if not raw:
        raise DatasetError("no items")
    if len(raw) > MAX_ITEMS_PER_WRITE:
        raise DatasetError(f"{len(raw)} items; the limit per write is {MAX_ITEMS_PER_WRITE}")
    items = []
    for n, obj in enumerate(raw, 1):
        try:
            items.append(ItemIn.model_validate(obj))
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(map(str, first["loc"])) or "item"
            raise DatasetError(f"item {n}: {where}: {first['msg']}") from None
    return items


def _csv_cell(value: str) -> Any:
    """CSV cells that look like JSON arrays/objects are parsed; everything else is a string."""
    s = value.strip()
    if s[:1] in "[{":
        try:
            return json.loads(s)
        except json.JSONDecodeError:
            pass
    return value


def parse_upload(content: bytes, fmt: UploadFormat) -> list[ItemIn]:
    """Parse an uploaded file.

    - json: an array of items; jsonl: one item per line.
      An item is {"input": ..., "expected_output": ..., "metadata": {...}}.
    - csv: a header row with `input` (required), `expected_output` and `metadata` (a JSON
      object) columns; any other column is added to metadata.
    """
    if len(content) > MAX_UPLOAD_BYTES:
        raise DatasetError(f"upload is larger than {MAX_UPLOAD_BYTES} bytes")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise DatasetError("upload is not UTF-8") from None
    raw: list[Any]
    try:
        if fmt == "json":
            raw = json.loads(text)
            if not isinstance(raw, list):
                raise DatasetError("JSON upload must be an array of items")
        elif fmt == "jsonl":
            raw = [json.loads(line) for line in text.splitlines() if line.strip()]
        else:
            raw = _parse_csv(text)
    except json.JSONDecodeError as exc:
        raise DatasetError(f"invalid JSON: {exc.msg} (line {exc.lineno})") from None
    return _validate_items(raw)


def _parse_csv(text: str) -> list[dict[str, Any]]:
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames or "input" not in reader.fieldnames:
        raise DatasetError("CSV needs a header row with an `input` column")
    rows = []
    for n, row in enumerate(reader, 1):
        if None in row:
            raise DatasetError(f"CSV row {n} has more cells than the header")
        meta = _csv_cell(row.pop("metadata", "") or "{}")
        if not isinstance(meta, dict):
            raise DatasetError(f"CSV row {n}: metadata must be a JSON object")
        expected = row.pop("expected_output", "")
        item = {
            "input": _csv_cell(row.pop("input")),
            "expected_output": _csv_cell(expected) if expected != "" else None,
            "metadata": {**meta, **{k: v for k, v in row.items() if v != ""}},
        }
        rows.append(item)
    return rows


async def latest_version(session: AsyncSession, dataset_id: uuid.UUID) -> DatasetVersion | None:
    return await session.scalar(
        select(DatasetVersion)
        .where(DatasetVersion.dataset_id == dataset_id)
        .order_by(DatasetVersion.version.desc())
        .limit(1)
    )


async def add_version(
    session: AsyncSession,
    dataset: Dataset,
    items: list[ItemIn],
    *,
    mode: WriteMode = "append",
    note: str | None = None,
    source_trace_id: uuid.UUID | None = None,
) -> DatasetVersion:
    """Write the next version: the previous items (append) or none (replace), then `items`.

    Locks the dataset row so concurrent writers get consecutive version numbers.
    Runs in the caller's transaction.
    """
    await session.execute(select(Dataset.id).where(Dataset.id == dataset.id).with_for_update())
    prev = await latest_version(session, dataset.id)
    kept: list[DatasetItem] = []
    if prev is not None and mode == "append":
        kept = list(
            await session.scalars(
                select(DatasetItem)
                .where(DatasetItem.dataset_version_id == prev.id)
                .order_by(DatasetItem.position)
            )
        )
    total = len(kept) + len(items)
    if total > 100_000:
        raise DatasetError("a dataset version is limited to 100,000 items")
    version = DatasetVersion(
        id=uuid.uuid4(),
        dataset_id=dataset.id,
        version=(prev.version if prev else 0) + 1,
        item_count=total,
        note=(note or "")[:200] or None,
    )
    session.add(version)
    await session.flush()
    rows = [
        {
            "id": uuid.uuid4(),
            "dataset_version_id": version.id,
            "item_key": old.item_key,
            "position": pos,
            "input": old.input,
            "expected_output": old.expected_output,
            "metadata": old.metadata_,
            "source_trace_id": old.source_trace_id,
        }
        for pos, old in enumerate(kept)
    ] + [
        {
            "id": uuid.uuid4(),
            "dataset_version_id": version.id,
            "item_key": uuid.uuid4(),
            "position": len(kept) + n,
            "input": it.input,
            "expected_output": it.expected_output,
            "metadata": it.metadata,
            "source_trace_id": source_trace_id,
        }
        for n, it in enumerate(items)
    ]
    # Core insert (column names, not ORM attributes); chunked under asyncpg's parameter limit.
    for start in range(0, len(rows), 1000):
        await session.execute(DatasetItem.__table__.insert(), rows[start : start + 1000])
    return version
