"""Dataset endpoints used by the web UI and scripts.

Like the read endpoints, these are unauthenticated for now (local single-user UI); see
DECISIONS.md. List endpoints are paginated.
"""

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from evalforge_api.datasets import (
    MAX_UPLOAD_BYTES,
    DatasetError,
    ItemIn,
    UploadFormat,
    WriteMode,
    add_version,
    latest_version,
    parse_upload,
)
from evalforge_api.db import get_session
from evalforge_api.models import Dataset, DatasetItem, DatasetVersion, Project, Trace
from evalforge_api.routes.read import Limit, PageNo
from evalforge_api.schemas import Page

router = APIRouter(prefix="/v1/datasets", tags=["datasets"])
Session = Annotated[AsyncSession, Depends(get_session)]


class DatasetCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: uuid.UUID
    name: Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[\w.\- ]+$")]
    description: Annotated[str, Field(max_length=2000)] | None = None


class DatasetOut(BaseModel):
    id: uuid.UUID
    project_id: uuid.UUID
    name: str
    description: str | None
    created_at: datetime
    latest_version: int | None
    item_count: int


class VersionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    dataset_id: uuid.UUID
    version: int
    item_count: int
    note: str | None
    created_at: datetime


class ItemOut(BaseModel):
    id: uuid.UUID
    item_key: uuid.UUID
    position: int
    input: Any
    expected_output: Any
    metadata: dict[str, Any] | None
    source_trace_id: uuid.UUID | None


class ItemsWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ItemIn]
    mode: WriteMode = "append"
    note: Annotated[str, Field(max_length=200)] | None = None


class FromTrace(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trace_id: uuid.UUID


def _out(d: Dataset, v: DatasetVersion | None) -> DatasetOut:
    return DatasetOut(
        id=d.id,
        project_id=d.project_id,
        name=d.name,
        description=d.description,
        created_at=d.created_at,
        latest_version=v.version if v else None,
        item_count=v.item_count if v else 0,
    )


async def _dataset(session: AsyncSession, dataset_id: uuid.UUID) -> Dataset:
    d = await session.get(Dataset, dataset_id)
    if d is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "dataset not found")
    return d


@router.post("", status_code=status.HTTP_201_CREATED, response_model=DatasetOut)
async def create_dataset(body: DatasetCreate, session: Session) -> DatasetOut:
    if await session.get(Project, body.project_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "project not found")
    d = Dataset(project_id=body.project_id, name=body.name.strip(), description=body.description)
    session.add(d)
    try:
        await session.commit()
    except IntegrityError:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"dataset {body.name!r} already exists in this project"
        ) from None
    await session.refresh(d)
    return _out(d, None)


@router.get("", response_model=Page[DatasetOut])
async def list_datasets(
    session: Session, project_id: uuid.UUID | None = None, page: PageNo = 1, limit: Limit = 50
) -> Page[DatasetOut]:
    base = select(Dataset)
    if project_id is not None:
        base = base.where(Dataset.project_id == project_id)
    total = await session.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = list(
        await session.scalars(
            base.order_by(Dataset.created_at.desc(), Dataset.id)
            .offset((page - 1) * limit)
            .limit(limit)
        )
    )
    return Page[DatasetOut](
        items=[_out(d, await latest_version(session, d.id)) for d in rows],
        page=page,
        limit=limit,
        total=total,
    )


@router.get("/{dataset_id}", response_model=DatasetOut)
async def get_dataset(dataset_id: uuid.UUID, session: Session) -> DatasetOut:
    d = await _dataset(session, dataset_id)
    return _out(d, await latest_version(session, d.id))


@router.get("/{dataset_id}/versions", response_model=Page[VersionOut])
async def list_versions(
    dataset_id: uuid.UUID, session: Session, page: PageNo = 1, limit: Limit = 50
) -> Page[VersionOut]:
    await _dataset(session, dataset_id)
    base = select(DatasetVersion).where(DatasetVersion.dataset_id == dataset_id)
    total = await session.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = await session.scalars(
        base.order_by(DatasetVersion.version.desc()).offset((page - 1) * limit).limit(limit)
    )
    return Page[VersionOut](
        items=[VersionOut.model_validate(v) for v in rows], page=page, limit=limit, total=total
    )


@router.get("/{dataset_id}/items", response_model=Page[ItemOut])
async def list_items(
    dataset_id: uuid.UUID,
    session: Session,
    version: Annotated[int | None, Query(ge=1, description="default: latest")] = None,
    page: PageNo = 1,
    limit: Limit = 50,
) -> Page[ItemOut]:
    await _dataset(session, dataset_id)
    if version is None:
        v = await latest_version(session, dataset_id)
    else:
        v = await session.scalar(
            select(DatasetVersion).where(
                DatasetVersion.dataset_id == dataset_id, DatasetVersion.version == version
            )
        )
        if v is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "version not found")
    if v is None:
        return Page[ItemOut](items=[], page=page, limit=limit, total=0)
    rows = await session.scalars(
        select(DatasetItem)
        .where(DatasetItem.dataset_version_id == v.id)
        .order_by(DatasetItem.position)
        .offset((page - 1) * limit)
        .limit(limit)
    )
    items = [
        ItemOut(
            id=i.id,
            item_key=i.item_key,
            position=i.position,
            input=i.input,
            expected_output=i.expected_output,
            metadata=i.metadata_,
            source_trace_id=i.source_trace_id,
        )
        for i in rows
    ]
    return Page[ItemOut](items=items, page=page, limit=limit, total=v.item_count)


async def _write(
    session: AsyncSession,
    d: Dataset,
    items: list[ItemIn],
    *,
    mode: WriteMode = "append",
    note: str | None = None,
    source_trace_id: uuid.UUID | None = None,
) -> VersionOut:
    try:
        v = await add_version(
            session, d, items, mode=mode, note=note, source_trace_id=source_trace_id
        )
    except DatasetError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from None
    await session.commit()
    await session.refresh(v)
    return VersionOut.model_validate(v)


@router.post("/{dataset_id}/items", status_code=201, response_model=VersionOut)
async def add_items(dataset_id: uuid.UUID, body: ItemsWrite, session: Session) -> VersionOut:
    """Write a new version with these items appended (or replacing all items)."""
    if not body.items:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "no items")
    d = await _dataset(session, dataset_id)
    return await _write(session, d, body.items, mode=body.mode, note=body.note)


@router.post("/{dataset_id}/upload", status_code=201, response_model=VersionOut)
async def upload(
    dataset_id: uuid.UUID,
    request: Request,
    session: Session,
    format: UploadFormat,
    mode: WriteMode = "append",
    filename: Annotated[str | None, Query(max_length=150)] = None,
) -> VersionOut:
    """Upload a CSV, JSON array or JSONL file as the raw request body."""
    d = await _dataset(session, dataset_id)
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_UPLOAD_BYTES:
            raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "upload too large")
    try:
        items = parse_upload(bytes(body), format)
    except DatasetError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from None
    note = f"upload {filename}" if filename else f"upload ({format})"
    return await _write(session, d, items, mode=mode, note=note)


@router.post("/{dataset_id}/items/from-trace", status_code=201, response_model=VersionOut)
async def add_from_trace(dataset_id: uuid.UUID, body: FromTrace, session: Session) -> VersionOut:
    """One-click capture: the trace's input becomes the item input and its output the
    expected output (edit later by uploading a corrected version)."""
    d = await _dataset(session, dataset_id)
    trace = await session.get(Trace, body.trace_id)
    if trace is None or trace.project_id != d.project_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "trace not found in this project")
    item = ItemIn(
        input=trace.input,
        expected_output=trace.output,
        metadata={**(trace.metadata_ or {}), "source": "trace"},
    )
    return await _write(session, d, [item], note=f"from trace {trace.id}", source_trace_id=trace.id)
