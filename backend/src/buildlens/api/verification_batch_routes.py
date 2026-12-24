"""Queue an operator-approved verification session as background jobs."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from buildlens.api.build_completion_routes import engine
from buildlens.api.build_routes import Transition, operation, service
from buildlens.api.dependencies import get_job_service
from buildlens.api.job_routes import job_errors
from buildlens.api.planning_routes import _body
from buildlens.application.jobs import JobService
from buildlens.application.verification_jobs import submit_batch
from buildlens.domain.build_verification_session import VerificationSession
from buildlens.domain.jobs import Job

router = APIRouter(prefix="/api/v1/projects/{project}/builds/{run}", tags=["build completion"])


class BatchResponse(BaseModel):
    group: UUID
    state: VerificationSession
    jobs: list[Job]


@router.post("/verification/{session}/batch", response_model=BatchResponse, status_code=202)
async def start_batch(
    request: Request,
    project: UUID,
    run: UUID,
    session: UUID,
    jobs: JobService = Depends(get_job_service),
) -> BatchResponse:
    """Needs the same operator authority as ``advance`` and a session that is already approved."""
    builds = service(request)
    payload = await _body(request, Transition)
    with job_errors():
        state, queued = await operation(
            lambda: submit_batch(
                engine(request, builds),
                jobs,
                project,
                run,
                session,
                payload.generation,
                payload.request,
            )
        )
    return BatchResponse(group=payload.request, state=state, jobs=list(queued))
