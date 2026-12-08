import logging
from typing import Annotated

from arq import ArqRedis
from fastapi import APIRouter, Depends, HTTPException, Request, status

from evalforge_api.auth import require_project
from evalforge_api.ingestion import INGEST_JOB
from evalforge_api.models import Project
from evalforge_api.schemas import IngestAccepted, IngestBatch

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1", tags=["ingestion"])


@router.post("/ingest", status_code=status.HTTP_202_ACCEPTED, response_model=IngestAccepted)
async def ingest(
    batch: IngestBatch,
    request: Request,
    project: Annotated[Project, Depends(require_project)],
) -> IngestAccepted:
    """Validate a batch and queue it for the worker. Re-sending the same IDs is harmless."""
    queue: ArqRedis = request.app.state.queue
    try:
        await queue.enqueue_job(INGEST_JOB, str(project.id), batch.model_dump(mode="json"))
    except Exception as exc:
        log.exception("failed to enqueue ingest batch", extra={"project_id": str(project.id)})
        # 503 tells the SDK to retry later.
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "queue unavailable") from exc
    log.info(
        "ingest batch queued",
        extra={
            "project_id": str(project.id),
            "traces": len(batch.traces),
            "spans": len(batch.spans),
        },
    )
    return IngestAccepted(traces=len(batch.traces), spans=len(batch.spans))
