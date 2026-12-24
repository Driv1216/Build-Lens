"""Stage 39 routes: pipeline readiness and planning, durable jobs and worker liveness.

These routes only enqueue and read. Nothing here runs a job inside the API process.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from buildlens.api.dependencies import get_job_service, get_pipeline_service
from buildlens.api.job_schemas import (
    CancelRequest,
    EventPage,
    LedgerResponse,
    PipelineRunRequest,
    PipelineRunResponse,
    PlanRequest,
    PlanResponse,
    RetryRequest,
    ledger_response,
    plan_response,
)
from buildlens.application.jobs import (
    JobConflictError,
    JobFailure,
    JobLimitError,
    JobNotFoundError,
    JobsDisabledError,
    JobService,
)
from buildlens.application.pipeline import (
    PipelineBlockedError,
    PipelinePlanChangedError,
    PipelineService,
    SnapshotRequiredError,
)
from buildlens.application.projects import ProjectNotFoundError
from buildlens.application.snapshots import ScanBusyError
from buildlens.domain.inspection import InspectionError
from buildlens.domain.jobs import (
    TERMINAL,
    Job,
    JobKind,
    JobPage,
    JobRequest,
    JobState,
    WorkerReport,
)

router = APIRouter(prefix="/api/v1/projects/{project_id}", tags=["jobs"])
runtime_router = APIRouter(prefix="/api/v1/workers", tags=["jobs"])

STREAM_SECONDS = 600.0
STREAM_POLL_SECONDS = 1.0
STREAM_KEEPALIVE_SECONDS = 15.0
_STATUS: tuple[tuple[type[Exception], int, str], ...] = (
    (ProjectNotFoundError, 404, "PROJECT_NOT_FOUND"),
    (JobNotFoundError, 404, "JOB_NOT_FOUND"),
    (JobsDisabledError, 409, "JOBS_DISABLED"),
    (PipelinePlanChangedError, 409, "PIPELINE_PLAN_CHANGED"),
    (PipelineBlockedError, 409, "PIPELINE_BLOCKED"),
    (SnapshotRequiredError, 409, "SNAPSHOT_REQUIRED"),
    (ScanBusyError, 409, "SCAN_BUSY"),
    (JobLimitError, 429, "JOB_LIMIT_REACHED"),
)


@contextmanager
def job_errors() -> Iterator[None]:
    try:
        yield
    except JobConflictError as error:
        raise HTTPException(409, {"code": error.code, "message": str(error)}) from error
    except InspectionError as error:
        raise HTTPException(
            error.status_code, {"code": error.code, "message": error.message}
        ) from error
    except JobFailure as error:
        raise HTTPException(422, {"code": error.code, "message": "Unsupported job."}) from error
    except tuple(item[0] for item in _STATUS) as error:
        status, code = next((s, c) for kind, s, c in _STATUS if isinstance(error, kind))
        raise HTTPException(status, {"code": code, "message": str(error)}) from error


@router.get("/pipeline", response_model=LedgerResponse)
def pipeline_readiness(
    project_id: UUID,
    pipeline: PipelineService = Depends(get_pipeline_service),
    jobs: JobService = Depends(get_job_service),
) -> LedgerResponse:
    with job_errors():
        return ledger_response(
            pipeline.ledger(project_id), jobs.store.unfinished(project_id), jobs.enabled
        )


@router.post("/pipeline/plan", response_model=PlanResponse)
def plan(
    project_id: UUID,
    body: PlanRequest,
    pipeline: PipelineService = Depends(get_pipeline_service),
) -> PlanResponse:
    with job_errors():
        value, comparison = pipeline.plan(
            project_id, body.snapshot, include_embeddings=body.include_embeddings
        )
        return plan_response(value, comparison)


@router.post("/jobs/pipeline", response_model=PipelineRunResponse, status_code=202)
def run_pipeline(
    project_id: UUID,
    body: PipelineRunRequest,
    pipeline: PipelineService = Depends(get_pipeline_service),
    jobs: JobService = Depends(get_job_service),
) -> PipelineRunResponse:
    with job_errors():
        group = jobs.pipeline_group(body.request, body.digest)
        created = jobs.replay(project_id, group)
        if not created:
            confirmed = pipeline.confirm(
                project_id,
                body.digest,
                body.snapshot,
                include_embeddings=body.include_embeddings,
            )
            created = jobs.submit_pipeline(confirmed, group)
        return PipelineRunResponse(group=body.request, jobs=list(created))


@router.post("/jobs", response_model=Job, status_code=202)
def submit_job(
    project_id: UUID, body: JobRequest, jobs: JobService = Depends(get_job_service)
) -> Job:
    with job_errors():
        return jobs.submit(project_id, body)


@router.get("/jobs", response_model=JobPage)
def list_jobs(
    project_id: UUID,
    state: JobState | None = None,
    kind: JobKind | None = None,
    group: UUID | None = None,
    cursor: int | None = Query(None, ge=0),
    limit: int = Query(50, ge=1, le=100),
    jobs: JobService = Depends(get_job_service),
) -> JobPage:
    return jobs.store.page(
        project_id, state=state, kind=kind, group=group, cursor=cursor, limit=limit
    )


@router.get("/jobs/{job_id}", response_model=Job)
def get_job(project_id: UUID, job_id: UUID, jobs: JobService = Depends(get_job_service)) -> Job:
    with job_errors():
        return jobs.store.get(project_id, job_id)


@router.get("/jobs/{job_id}/events", response_model=EventPage)
def job_events(
    project_id: UUID,
    job_id: UUID,
    after: int = Query(0, ge=0),
    limit: int = Query(200, ge=1, le=500),
    jobs: JobService = Depends(get_job_service),
) -> EventPage:
    with job_errors():
        jobs.store.get(project_id, job_id)
        return EventPage(items=list(jobs.store.events(project_id, job_id, after, limit)))


@router.get("/jobs/{job_id}/stream")
async def stream_job(
    request: Request,
    project_id: UUID,
    job_id: UUID,
    after: int = Query(0, ge=0),
    last_event_id: str | None = Header(None),
    jobs: JobService = Depends(get_job_service),
) -> StreamingResponse:
    """Follow persisted events. Each poll borrows a connection briefly and holds none between."""
    if last_event_id and last_event_id.isdecimal() and len(last_event_id) <= 19:
        after = max(after, int(last_event_id))
    with job_errors():
        await asyncio.to_thread(jobs.store.get, project_id, job_id)

    async def follow(position: int) -> AsyncIterator[str]:
        deadline = time.monotonic() + STREAM_SECONDS
        spoke = time.monotonic()
        shown: Job | None = None
        while True:
            # Job first: once it reads as finished, the events read next are the complete list.
            job = await asyncio.to_thread(jobs.store.get, project_id, job_id)
            events = await asyncio.to_thread(jobs.store.events, project_id, job_id, position, 200)
            for item in events:
                position = item.sequence
                yield f"id: {position}\nevent: job-event\ndata: {item.model_dump_json()}\n\n"
            if events or job != shown:
                shown, spoke = job, time.monotonic()
                yield f"event: job\ndata: {job.model_dump_json()}\n\n"
            if len(events) == 200:
                continue
            if job.state in TERMINAL or time.monotonic() >= deadline:
                return
            if await request.is_disconnected():
                return
            if time.monotonic() - spoke >= STREAM_KEEPALIVE_SECONDS:
                spoke = time.monotonic()
                yield ": waiting\n\n"
            await asyncio.sleep(STREAM_POLL_SECONDS)

    return StreamingResponse(
        follow(after),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no"},
    )


@router.post("/jobs/{job_id}/cancel", response_model=Job)
def cancel_job(
    project_id: UUID,
    job_id: UUID,
    body: CancelRequest,
    jobs: JobService = Depends(get_job_service),
) -> Job:
    with job_errors():
        return jobs.cancel(project_id, job_id, body.request)


@router.post("/jobs/{job_id}/retry", response_model=Job)
def retry_job(
    project_id: UUID,
    job_id: UUID,
    body: RetryRequest,
    jobs: JobService = Depends(get_job_service),
) -> Job:
    with job_errors():
        return jobs.retry(project_id, job_id, body.request, body.fingerprint)


@runtime_router.get("", response_model=WorkerReport)
def workers(jobs: JobService = Depends(get_job_service)) -> WorkerReport:
    return jobs.store.workers()
