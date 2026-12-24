"""Shared application contracts for the engineering workbench and native tools."""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from threading import Event
from time import monotonic
from typing import TypeVar, cast
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import Field, ValidationError
from sqlalchemy.exc import SQLAlchemyError

from buildlens.application.routing import RouteRefusedError, RouteStaleError
from buildlens.application.tools import Scope, ToolError, Work
from buildlens.domain.planning import Draft, Intent
from buildlens.domain.tools import Contract, Json
from buildlens.infrastructure.planning_runtime import PlanningRuntime, planning_runtime

plans = APIRouter(prefix="/api/v1/projects/{project}/plans", tags=["plans"])
tools = APIRouter(
    prefix="/api/v1/projects/{project}/snapshots/{snapshot}/tools",
    tags=["native-tools"],
)


class Create(Contract):
    intent: Intent
    request_id: UUID = Field(default_factory=uuid4)


class Revise(Create):
    parent: UUID


class Confirm(Contract):
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")


class ConfirmCandidate(Confirm):
    prepare: bool = False


class Publish(Contract):
    request_id: UUID | None = None


class Invocation(Contract):
    tool: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    version: int = Field(default=1, ge=1)
    arguments: Json = Field(default_factory=dict)


T = TypeVar("T", bound=Contract)
R = TypeVar("R")


def _error(error: ToolError) -> HTTPException:
    status = {
        "invalid": 422,
        "denied": 403,
        "conflict": 409,
        "busy": 409,
        "timeout": 408,
        "cancelled": 408,
        "integrity_failed": 409,
        "failed": 503,
    }.get(error.outcome, 404 if error.code.endswith("NOT_FOUND") else 503)
    detail = {"code": error.code, "message": error.code.replace("_", " ").title()}
    if isinstance(error, RouteStaleError):
        detail["reason"] = error.reason
    elif isinstance(error, RouteRefusedError) and error.decision is not None:
        detail["decision"] = str(error.decision)
    return HTTPException(status, detail)


async def _body(request: Request, schema: type[T]) -> T:
    try:
        data = bytearray()
        async with asyncio.timeout(5):
            async for part in request.stream():
                if len(data) + len(part) > 262_144:
                    raise HTTPException(413, {"code": "PLAN_REQUEST_BYTE_LIMIT"})
                data.extend(part)
        return cast(T, schema.model_validate_json(data))
    except ValidationError:
        raise _error(ToolError("INVALID_PLANNING_REQUEST", "invalid")) from None
    except TimeoutError:
        raise _error(ToolError("REQUEST_DEADLINE", "timeout")) from None


async def _run(call: Callable[[], R]) -> R:
    try:
        return await asyncio.to_thread(call)
    except ToolError as error:
        raise _error(error) from None
    except SQLAlchemyError:
        raise _error(ToolError("PLAN_DATABASE_UNAVAILABLE")) from None


async def _async(call: Awaitable[R]) -> R:
    try:
        return await call
    except ToolError as error:
        raise _error(error) from None
    except SQLAlchemyError:
        raise _error(ToolError("PLAN_DATABASE_UNAVAILABLE")) from None


def _runtime(request: Request) -> PlanningRuntime:
    return planning_runtime(request.app.state)


@tools.get("")
async def discover(request: Request, project: UUID, snapshot: UUID) -> list[Json]:
    def operation() -> list[Json]:
        return [
            item.model_dump(mode="json")
            for item in _runtime(request).dispatcher.discover(Scope(project, snapshot, "api"))
        ]

    return await _run(operation)


@tools.post("/invoke")
async def invoke(request: Request, project: UUID, snapshot: UUID) -> Json:
    payload = await _body(request, Invocation)
    cancelled = Event()

    async def watch() -> None:
        while not cancelled.is_set():
            if await request.is_disconnected():
                cancelled.set()
                return
            await asyncio.sleep(0.1)

    watcher = asyncio.create_task(watch())
    try:
        result = await _run(
            lambda: _runtime(request).dispatcher.invoke(
                Scope(project, snapshot, "api"),
                payload.tool,
                payload.arguments,
                Work(monotonic() + 20, cancelled),
                payload.version,
            )
        )
        return cast(Json, result.model_dump(mode="json"))
    finally:
        cancelled.set()
        watcher.cancel()
        with suppress(asyncio.CancelledError):
            await watcher


@tools.get("/receipts/{invocation}")
async def receipt(request: Request, project: UUID, snapshot: UUID, invocation: UUID) -> Json:
    result = await _run(
        lambda: _runtime(request).inventory.receipt(
            Scope(project, snapshot, "api"),
            invocation,
        )
    )
    return cast(Json, result.model_dump(mode="json"))


@plans.get("")
async def list_plans(
    request: Request,
    project: UUID,
    limit: int = Query(30, ge=1, le=100),
    offset: int = Query(0, ge=0, le=10000),
) -> list[Json]:
    return await _run(lambda: _runtime(request).store.list_plans(project, limit, offset))


@plans.post("")
async def create(request: Request, project: UUID) -> Json:
    payload = await _body(request, Create)
    return await _run(
        lambda: _runtime(request).planning.create(
            project,
            payload.intent,
            payload.request_id,
        )
    )


@plans.get("/{plan}")
async def show(request: Request, project: UUID, plan: UUID) -> Json:
    return await _run(lambda: _runtime(request).planning.get(project, plan))


@plans.post("/{plan}/revise")
async def revise(request: Request, project: UUID, plan: UUID) -> Json:
    payload = await _body(request, Revise)
    return await _run(
        lambda: _runtime(request).planning.revise(
            project,
            plan,
            payload.intent,
            payload.parent,
            payload.request_id,
        )
    )


@plans.post("/{plan}/prepare")
async def prepare(request: Request, project: UUID, plan: UUID) -> Json:
    return await _run(lambda: _runtime(request).planning.prepare(project, plan))


@plans.post("/{plan}/draft")
async def draft(request: Request, project: UUID, plan: UUID) -> Json:
    payload = await _body(request, Draft)
    return await _run(lambda: _runtime(request).planning.submit_draft(project, plan, payload))


@plans.post("/{plan}/preview")
async def preview(request: Request, project: UUID, plan: UUID) -> Json:
    return await _async(_runtime(request).planning.preview(project, plan))


@plans.post("/{plan}/generate")
async def generate(request: Request, project: UUID, plan: UUID) -> Json:
    payload = await _body(request, Confirm)
    return await _async(_runtime(request).planning.generate(project, plan, payload.digest))


@plans.post("/{plan}/candidates/{candidate}/confirm")
async def candidate(
    request: Request,
    project: UUID,
    plan: UUID,
    candidate: UUID,
) -> Json:
    payload = await _body(request, ConfirmCandidate)
    return await _run(
        lambda: _runtime(request).planning.confirm_candidate(
            project,
            plan,
            candidate,
            payload.digest,
            payload.prepare,
        )
    )


@plans.post("/{plan}/publish")
async def publish(request: Request, project: UUID, plan: UUID) -> Json:
    payload = await _body(request, Publish)
    data = await _run(lambda: _runtime(request).planning.publish(project, plan, payload.request_id))
    return scoped_revision(request, project, data)


@plans.post("/{plan}/cancel")
async def cancel(request: Request, project: UUID, plan: UUID) -> Json:
    return await _run(lambda: _runtime(request).planning.cancel(project, plan))


@plans.get("/{plan}/revisions")
async def revisions(
    request: Request,
    project: UUID,
    plan: UUID,
    limit: int = Query(30, ge=1, le=100),
    offset: int = Query(0, ge=0, le=10000),
) -> list[Json]:
    return await _run(lambda: _runtime(request).store.revisions(project, plan, limit, offset))


def scoped_revision(request: Request, project: UUID, info: Json) -> Json:
    from buildlens.api.build_sessions import authorize

    revision = info.get("revision")
    if isinstance(revision, dict) and revision.get("visual"):
        try:
            authorize(request, project)
        except HTTPException:
            return {"id": revision["id"], "digest": info["digest"], "access": "operator_required"}
    return info


@plans.get("/{plan}/revisions/{revision}")
async def read_revision(request: Request, project: UUID, plan: UUID, revision: UUID) -> Json:
    data = await _run(lambda: _runtime(request).planning.read_revision(project, plan, revision))
    return scoped_revision(request, project, data)


@plans.get("/{plan}/revisions/{revision}/export")
async def export_revision(request: Request, project: UUID, plan: UUID, revision: UUID) -> Response:
    payload = await _run(
        lambda: _runtime(request).store.canonical_revision(project, plan, revision)
    )
    import json

    if json.loads(payload).get("visual"):
        from buildlens.api.build_sessions import authorize

        authorize(request, project)
    return Response(
        payload,
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="buildlens-plan-{revision}.json"'},
    )


@plans.get("/{plan}/revisions/{revision}/verification")
async def verify_revision(request: Request, project: UUID, plan: UUID, revision: UUID) -> Json:
    data = await _run(lambda: _runtime(request).planning.verify_revision(project, plan, revision))
    return scoped_revision(request, project, data)
