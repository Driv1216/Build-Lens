"""Project-scoped request-driven Investigator. Previewing never sends a request."""

import asyncio
from contextlib import suppress
from threading import Event
from typing import cast
from uuid import UUID, uuid4

from fastapi import APIRouter, Query, Request
from pydantic import Field

from buildlens.api.planning_routes import _async, _body, _run, _runtime
from buildlens.domain.investigation import Intent
from buildlens.domain.tools import Contract, Json

router = APIRouter(prefix="/api/v1/projects/{project}/investigations", tags=["investigations"])


class Start(Contract):
    intent: Intent
    request_id: UUID = Field(default_factory=uuid4)


class Mutation(Contract):
    expected_checkpoint: int = Field(ge=0)
    request_id: UUID
    manual: bool = False


class Approval(Mutation):
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")


@router.post("")
async def start(request: Request, project: UUID) -> Json:
    payload = await _body(request, Start)
    state = await _run(
        lambda: _runtime(request).investigator.create(project, payload.intent, payload.request_id)
    )
    return cast(Json, state.model_dump(mode="json"))


@router.get("")
async def history(
    request: Request, project: UUID, limit: int = Query(30, ge=1, le=100)
) -> list[Json]:
    return cast(
        list[Json],
        await _run(lambda: _runtime(request).investigator.store.list_runs(project, limit)),
    )


@router.get("/{run}")
async def get(request: Request, project: UUID, run: UUID) -> Json:
    state = await _run(lambda: _runtime(request).investigator.store.get(project, run))
    return cast(Json, state.model_dump(mode="json"))


@router.get("/{run}/events")
async def events(
    request: Request, project: UUID, run: UUID, after: int = Query(0, ge=0)
) -> list[Json]:
    return cast(
        list[Json],
        await _run(lambda: _runtime(request).investigator.store.events(project, run, after)),
    )


async def _watch(request: Request, stop: Event) -> None:
    while not stop.is_set():
        if await request.is_disconnected():
            stop.set()
            return
        await asyncio.sleep(0.1)


@router.post("/{run}/slice")
async def advance(request: Request, project: UUID, run: UUID) -> Json:
    payload = await _body(request, Mutation)
    stop = Event()
    watcher = asyncio.create_task(_watch(request, stop))
    try:
        state = await _run(
            lambda: _runtime(request).investigator.slice(
                project, run, payload.expected_checkpoint, payload.request_id, stop, payload.manual
            )
        )
        return cast(Json, state.model_dump(mode="json"))
    finally:
        stop.set()
        watcher.cancel()
        with suppress(asyncio.CancelledError):
            await watcher


@router.get("/{run}/preview")
async def preview(request: Request, project: UUID, run: UUID) -> Json:
    return await _async(_runtime(request).investigator.preview(project, run))


@router.post("/{run}/approve")
async def approve(request: Request, project: UUID, run: UUID) -> Json:
    payload = await _body(request, Approval)
    stop = Event()
    watcher = asyncio.create_task(_watch(request, stop))
    try:
        state = await _async(
            _runtime(request).investigator.approve(
                project, run, payload.expected_checkpoint, payload.request_id, payload.digest, stop
            )
        )
        return cast(Json, state.model_dump(mode="json"))
    finally:
        stop.set()
        watcher.cancel()
        with suppress(asyncio.CancelledError):
            await watcher


class Handoff(Mutation):
    selected_findings: list[str] = Field(max_length=12)


@router.post("/{run}/handoff")
async def handoff(request: Request, project: UUID, run: UUID) -> Json:
    payload = await _body(request, Handoff)
    return await _run(
        lambda: _runtime(request).investigator.handoff(
            project, run, payload.selected_findings, payload.request_id, payload.expected_checkpoint
        )
    )


@router.get("/{run}/evidence/{reference}")
async def replay(request: Request, project: UUID, run: UUID, reference: str) -> Json:
    return await _run(lambda: _runtime(request).investigator.replay(project, run, reference))


@router.post("/{run}/{command}")
async def control(request: Request, project: UUID, run: UUID, command: str) -> Json:
    payload = await _body(request, Mutation)
    state = await _run(
        lambda: _runtime(request).investigator.control(
            project, run, payload.expected_checkpoint, payload.request_id, command
        )
    )
    return cast(Json, state.model_dump(mode="json"))


@router.get("/{run}/report")
async def report(request: Request, project: UUID, run: UUID) -> Json:
    return await _run(lambda: _runtime(request).investigator.inspect_report(project, run))
