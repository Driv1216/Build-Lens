"""Project-paired production workflows. No raw LangGraph configuration is accepted."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Coroutine
from typing import Any, TypeVar, cast
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from psycopg import Error as PostgresError
from pydantic import Field
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from buildlens.api.build_sessions import authorize
from buildlens.api.planning_routes import _body, _error
from buildlens.application.agent_runtime import LangGraphRuntime
from buildlens.application.runtime_native import NativeServices
from buildlens.application.tools import ToolError
from buildlens.application.tracing import separate_episode
from buildlens.domain.agent_runtime import (
    Mutation,
    ResumeWorkflow,
    RuntimeConflict,
    StartWorkflow,
    Workflow,
)
from buildlens.infrastructure.persistence.agent_runtime import WorkflowStore
from buildlens.infrastructure.planning_runtime import planning_runtime

T = TypeVar("T")

router = APIRouter(prefix="/api/v1/projects/{project}/runtime/workflows", tags=["runtime"])


def store(request: Request, project: UUID) -> WorkflowStore:
    authorize(request, project)
    settings = request.app.state.settings
    if not settings.runtime_enabled or settings.runtime_database_url is None:
        raise HTTPException(503, {"code": "RUNTIME_DISABLED"})
    return WorkflowStore(
        request.app.state.session_factory,
        installation_threads=settings.runtime_installation_threads,
        project_threads=settings.runtime_project_threads,
    )


def runtime(request: Request, project: UUID, workflow: Workflow | None = None) -> LangGraphRuntime:
    records = store(request, project)
    builds = verification = None
    if workflow and (
        workflow.spec.definition == "verification_repair" or workflow.spec.exploration is not None
    ):
        from buildlens.api.build_completion_routes import engine
        from buildlens.api.build_routes import service

        builds = service(request)
        verification = engine(request, builds)
    # Leave time inside the invocation for the journal and checkpoint writes around a step.
    seconds = max(5, request.app.state.settings.runtime_invocation_seconds - 10)
    repair = None
    if workflow and workflow.spec.repair is not None:
        if not request.app.state.settings.build_generation_enabled:
            raise HTTPException(503, {"code": "RUNTIME_REPAIR_GENERATION_DISABLED"})
        from contextlib import contextmanager

        from buildlens.api.build_routes import coding_agent
        from buildlens.application.runtime_repair import RepairServices
        from buildlens.infrastructure.structural.supervisor import SupervisedSourceReader

        if builds is None:
            raise HTTPException(409, {"code": "BUILD_REQUIRED"})
        active_builds = builds

        @contextmanager
        def agents() -> Any:
            worker = SupervisedSourceReader(max_rss_bytes=1024**3)
            try:
                yield coding_agent(request, active_builds, worker)
            finally:
                worker.close()

        repair = RepairServices(builds, verification, records, agents, seconds=seconds)
    investigator = planning_runtime(request.app.state).investigator
    episodes = None
    if workflow and workflow.spec.exploration is not None:
        from buildlens.api.build_routes import diagnostic_service
        from buildlens.application.runtime_episode import InvestigationEpisodes

        if builds is None:
            raise HTTPException(409, {"code": "BUILD_REQUIRED"})
        episodes = InvestigationEpisodes(investigator, diagnostic_service(request, builds))
    native = NativeServices(investigator, builds, verification, repair, episodes, seconds=seconds)
    settings = request.app.state.settings

    def dsn(value: str) -> str:
        return str(
            make_url(value).set(drivername="postgresql").render_as_string(hide_password=False)
        )

    return LangGraphRuntime(
        records,
        native,
        dsn(settings.runtime_database_url.get_secret_value()),
        dsn(settings.database_url),
        install_bytes=settings.runtime_installation_checkpoint_bytes,
        project_bytes=settings.runtime_project_checkpoint_bytes,
        timeout=settings.runtime_invocation_seconds,
    )


async def perform(call: Awaitable[T]) -> T:
    try:
        return await call
    except ToolError as error:
        raise _error(error) from None
    except RuntimeConflict as error:
        raise HTTPException(409, {"code": str(error)}) from None
    except (SQLAlchemyError, PostgresError, OSError):
        raise HTTPException(503, {"code": "RUNTIME_STORAGE_UNAVAILABLE"}) from None


async def durable_job(request: Request, call: Coroutine[Any, Any, T]) -> T:
    # Shield an admitted bounded invocation from transport disconnect; retain strong ownership.
    state = request.app.state
    if state.workflow_slots.locked():
        call.close()
        raise HTTPException(409, {"code": "RUNTIME_WORKER_BUSY"})
    await state.workflow_slots.acquire()

    async def run() -> T:
        try:
            writer = getattr(state, "trace_writer", None)
            if writer is None:
                return await perform(call)
            with separate_episode(
                writer,
                UUID(str(request.path_params["project"])),
                "runtime.job",
                state.settings.trace_tariffs,
            ):
                return await perform(call)
        finally:
            state.workflow_slots.release()

    task = asyncio.create_task(run())
    state.workflow_jobs.add(task)

    def done(completed: asyncio.Task[Any]) -> None:
        state.workflow_jobs.discard(completed)
        if not completed.cancelled():
            completed.exception()

    task.add_done_callback(done)
    return await asyncio.shield(task)


@router.post("")
async def create(request: Request, project: UUID) -> Workflow:
    store(request, project)
    payload = await _body(request, StartWorkflow)
    if payload.generation != 0:
        raise HTTPException(409, {"code": "RUNTIME_INITIAL_GENERATION_REQUIRED"})
    provisional = Workflow(id=payload.request, project=project, spec=payload.spec)
    service = runtime(request, project, provisional)
    return await perform(service.create(project, payload.spec, payload.request))


@router.get("")
async def history(request: Request, project: UUID) -> list[Workflow]:
    return await asyncio.to_thread(store(request, project).list_runs, project)


@router.get("/{run}")
async def inspect(request: Request, project: UUID, run: UUID) -> Workflow:
    return await perform(asyncio.to_thread(store(request, project).get, project, run))


@router.post("/{run}/advance")
async def advance(request: Request, project: UUID, run: UUID) -> Workflow:
    payload = await _body(request, Mutation)
    current = await inspect(request, project, run)
    return await durable_job(
        request,
        runtime(request, project, current).advance(
            project, run, payload.generation, payload.request
        ),
    )


@router.post("/{run}/resume")
async def resume(request: Request, project: UUID, run: UUID) -> Workflow:
    payload = await _body(request, ResumeWorkflow)
    current = await inspect(request, project, run)
    return await durable_job(
        request,
        runtime(request, project, current).advance(
            project, run, payload.generation, payload.request, payload.decision
        ),
    )


@router.post("/{run}/recover")
async def recover(request: Request, project: UUID, run: UUID) -> Workflow:
    payload = await _body(request, Mutation)
    current = await inspect(request, project, run)
    return await durable_job(
        request,
        runtime(request, project, current).advance(
            project, run, payload.generation, payload.request, recover=True
        ),
    )


@router.post("/{run}/cancel")
async def cancel(request: Request, project: UUID, run: UUID) -> Workflow:
    payload = await _body(request, Mutation)
    current = await inspect(request, project, run)
    return await perform(
        runtime(request, project, current).cancel(project, run, payload.generation, payload.request)
    )


class ApproveDecision(Mutation):
    confirmation: str = Field(pattern=r"^[a-f0-9]{64}$")
    review: str = Field(default="", max_length=4000)


class PreviewDecision(Mutation):
    review: str = Field(default="", max_length=4000)


@router.get("/{run}/preview")
@router.post("/{run}/preview")
async def preview(request: Request, project: UUID, run: UUID) -> Any:
    current = await inspect(request, project, run)
    review = ""
    if request.method == "POST":
        payload = await _body(request, PreviewDecision)
        if payload.generation != current.generation:
            raise HTTPException(409, {"code": "RUNTIME_GENERATION_OR_STATUS"})
        review = payload.review
    service = runtime(request, project, current)
    await perform(service.native.authority(current))
    return await perform(service.native.preview(current, review))


@router.post("/{run}/decisions")
async def decide(request: Request, project: UUID, run: UUID) -> Any:
    payload = await _body(request, ApproveDecision)
    current = await inspect(request, project, run)
    service = runtime(request, project, current)
    await perform(service.native.authority(current))
    value = await perform(service.native.preview(current, payload.review))
    if value["confirmation"] != payload.confirmation:
        raise HTTPException(409, {"code": "RUNTIME_NATIVE_PREVIEW_CHANGED"})
    return await perform(
        asyncio.to_thread(
            store(request, project).decide,
            current,
            payload.request,
            payload.generation,
            payload.confirmation,
            payload.review,
        )
    )


@router.get("/{run}/events")
async def events(request: Request, project: UUID, run: UUID, after: int = Query(0, ge=0)) -> Any:
    return await perform(asyncio.to_thread(store(request, project).events, project, run, after))


@router.get("/{run}/journal")
async def journal(request: Request, project: UUID, run: UUID) -> Any:
    return await perform(asyncio.to_thread(store(request, project).journal, project, run))


@router.get("/{run}/evidence/{reference}")
async def evidence(request: Request, project: UUID, run: UUID, reference: str) -> Any:
    current = await inspect(request, project, run)
    native = cast(NativeServices, runtime(request, project, current).native)
    projection = await native.inspect(current)
    if reference not in projection.get("evidence", {}):
        raise HTTPException(404, {"code": "RUNTIME_EVIDENCE_NOT_FOUND"})
    if current.spec.definition == "investigation":
        return await perform(
            asyncio.to_thread(
                native.investigator.replay, project, current.spec.native_run, reference
            )
        )
    # Raw protected captures continue to be served by the existing scoped Verify endpoint.
    return {
        "id": reference,
        "receipt": projection["evidence"][reference],
        "verification": str(current.spec.verification),
    }


@router.get("/{run}/stream")
async def stream(
    request: Request, project: UUID, run: UUID, after: int = Query(0, ge=0)
) -> StreamingResponse:
    current = await inspect(request, project, run)

    async def records() -> AsyncIterator[str]:
        cursor = after
        yield "event: projection\ndata: " + current.model_dump_json() + "\n\n"
        for _ in range(120):
            # Session expiry/revocation and project pairing apply to reconnect and ongoing streams.
            authorize(request, project)
            batch = await asyncio.to_thread(store(request, project).events, project, run, cursor)
            for item in batch:
                cursor = item["cursor"]
                yield f"id: {cursor}\nevent: progress\ndata: {json.dumps(item)}\n\n"
            if await request.is_disconnected():
                return
            latest = await asyncio.to_thread(store(request, project).get, project, run)
            if latest.status in {"complete", "cancelled"}:
                return
            yield ": keepalive\n\n"
            await asyncio.sleep(1)

    return StreamingResponse(
        records(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.get("/maintenance/usage")
@router.post("/maintenance/usage")
async def maintenance(request: Request, project: UUID) -> Any:
    from buildlens.infrastructure.runtime_maintenance import maintenance as maintain

    records = store(request, project)
    if request.method == "POST":
        await _body(request, Mutation)
    service = runtime(request, project)
    return await perform(
        maintain(
            records,
            service.owner_dsn,
            service.saver_dsn,
            project,
            days=request.app.state.settings.runtime_terminal_history_days,
            collect=request.method == "POST",
        )
    )
