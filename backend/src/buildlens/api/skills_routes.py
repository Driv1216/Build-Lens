"""Milestone G Stage 36 HTTP adapter under ``/api/v1/projects/{project}``.

All reads are project-paired. Mutations are JSON only, carry a request ID and an expected
revision or exact digest, and resolve the actor from the session. Trust approval and
revocation are terminal-only: a paired browser receives ``403`` with the exact confirmation
digest of its request so the operator can confirm it in the terminal. Responses, including
errors, are ``no-store`` and ``/skills`` and ``/skill-runs`` are excluded from automatic trace
capture (``api/trace_capture.py``). Local skills need no external access: these routes use
their own feature gate and never enable Stage 35 controls.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from typing import Literal, TypeVar, cast
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import SQLAlchemyError

from buildlens.api.external_auth import Gate, confirmation_digest, paired, terminal
from buildlens.api.skills_schemas import (
    Advance,
    Cancel,
    GithubImport,
    ProjectImport,
    Revoke,
    RunCreate,
    Trust,
    UploadChunk,
    UploadCommit,
    UploadOpen,
)
from buildlens.application.external_actions import Actor
from buildlens.application.external_ports import Page
from buildlens.application.skills_service import SkillService
from buildlens.domain.external import ExternalError, Json
from buildlens.infrastructure.skills_runtime import skills_runtime

router = APIRouter(prefix="/api/v1/projects/{project}", tags=["skills"])
B = TypeVar("B", bound=BaseModel)
R = TypeVar("R")
_BODY_LIMIT = 64 * 1024
_CHUNK_BODY_LIMIT = 384 * 1024
STATUS: dict[str, int] = {
    "expired_pairing": 401,
    "denial": 403,
    "terminal_auth_required": 403,
    "stale_authority": 409,
    "revision_conflict": 409,
    "duplicate_intent": 409,
    "delivery_unknown": 409,
    "unsupported_contract": 422,
    "invalid": 422,
    "not_found": 404,
    "exhausted_budget": 429,
    "disabled": 503,
    "audit_unavailable": 503,
    "unavailable": 503,
}
SKILLS = Gate(lambda request: bool(request.app.state.settings.skills_enabled), "SKILLS_DISABLED")


def _service(request: Request) -> SkillService:
    return skills_runtime(request.app.state).service


def _http(error: ExternalError) -> HTTPException:
    return HTTPException(
        STATUS.get(error.kind, 409),
        {
            "code": error.code,
            "kind": error.kind,
            "message": error.code.replace("_", " ").capitalize(),
        },
    )


async def _call(work: Awaitable[R]) -> R:
    try:
        return await work
    except ExternalError as error:
        raise _http(error) from None
    except SQLAlchemyError:
        raise HTTPException(
            503, {"code": "SKILL_PERSISTENCE_UNAVAILABLE", "kind": "unavailable"}
        ) from None


async def _raw(request: Request, limit: int = _BODY_LIMIT) -> bytes:
    data = bytearray()
    try:
        async with asyncio.timeout(10):
            async for part in request.stream():
                if len(data) + len(part) > limit:
                    raise HTTPException(
                        413, {"code": "SKILL_REQUEST_TOO_LARGE", "kind": "exhausted_budget"}
                    )
                data.extend(part)
    except TimeoutError:
        raise HTTPException(408, {"code": "SKILL_REQUEST_DEADLINE", "kind": "invalid"}) from None
    return bytes(data)


def _parse(raw: bytes, schema: type[B]) -> B:
    try:
        return cast(B, schema.model_validate_json(raw))
    except ValidationError:
        raise HTTPException(422, {"code": "SKILL_REQUEST_INVALID", "kind": "invalid"}) from None


def _paired(request: Request, project: UUID, *, recovery: bool = False) -> Actor:
    return paired(request, project, recovery=recovery, gate=SKILLS)


async def _paired_body(
    request: Request, project: UUID, schema: type[B], *, limit: int = _BODY_LIMIT
) -> tuple[B, Actor]:
    actor = _paired(request, project)
    return _parse(await _raw(request, limit), schema), actor


async def _terminal_body(request: Request, project: UUID, schema: type[B]) -> tuple[B, Actor]:
    """Terminal-only mutation. A paired browser is refused but receives the exact digest of
    the parsed request for terminal confirmation of the identical request."""
    raw = await _raw(request)
    try:
        actor = terminal(request, project, gate=SKILLS)
    except HTTPException as error:
        detail = error.detail
        if (
            error.status_code == 403
            and isinstance(detail, dict)
            and (detail.get("kind") == "terminal_auth_required")
        ):
            body = _parse(raw, schema)
            detail["code"] = "SKILL_TERMINAL_AUTH_REQUIRED"
            detail["confirmation_digest"] = confirmation_digest(body.model_dump(mode="json"))
        raise
    return _parse(raw, schema), actor


def _page(page: Page) -> Json:
    return {"items": list(page.items), "cursor": page.cursor}


Cursor = Query(default=None, max_length=512)
Limit = Query(default=25, ge=1, le=100)


# ------------------------------------------------------------------ discovery and review


@router.get("/skills")
async def list_skills(
    request: Request,
    project: UUID,
    view: Literal["discovery", "inventory"] = Query(default="discovery"),
    q: str | None = Query(default=None, max_length=200),
    cursor: str | None = Cursor,
    limit: int = Limit,
) -> Json:
    """``discovery``: trusted names and short descriptions only (model-facing).
    ``inventory``: every version for operator review, untrusted text marked as such."""
    actor = _paired(request, project, recovery=True)
    service = _service(request)
    if view == "discovery":
        return await _call(service.discover(project, actor, q, limit))
    return _page(await _call(service.inventory(project, cursor, limit)))


@router.get("/skills/versions/{version}")
async def get_version(
    request: Request,
    project: UUID,
    version: UUID,
    file: str | None = Query(default=None, max_length=512),
) -> Json:
    _paired(request, project, recovery=True)
    return await _call(_service(request).version(project, version, file))


@router.get("/skills/versions/{version}/diff")
async def diff_version(
    request: Request, project: UUID, version: UUID, against: UUID | None = Query(default=None)
) -> Json:
    _paired(request, project, recovery=True)
    return await _call(_service(request).diff(project, version, against))


@router.get("/skills/audit")
async def audit(
    request: Request, project: UUID, cursor: str | None = Cursor, limit: int = Limit
) -> Json:
    _paired(request, project, recovery=True)
    return _page(await _call(_service(request).audit(project, cursor, limit)))


# ------------------------------------------------------------------ imports


@router.post("/skills/imports/sessions")
async def open_upload(request: Request, project: UUID) -> Json:
    body, actor = await _paired_body(request, project, UploadOpen)
    return await _call(
        _service(request).open_session(
            project,
            actor,
            body.request_id,
            body.expected_total_bytes,
            body.expected_digest,
            body.publisher_claim,
        )
    )


@router.post("/skills/imports/sessions/{session}/chunks")
async def upload_chunk(request: Request, project: UUID, session: UUID) -> Json:
    body, actor = await _paired_body(request, project, UploadChunk, limit=_CHUNK_BODY_LIMIT)
    return await _call(
        _service(request).append_chunk(
            project,
            actor,
            session,
            body.request_id,
            body.offset,
            body.data,
            body.expected_revision,
        )
    )


@router.post("/skills/imports/sessions/{session}/commit")
async def commit_upload(request: Request, project: UUID, session: UUID) -> Json:
    body, actor = await _paired_body(request, project, UploadCommit)
    return await _call(
        _service(request).commit_session(
            project, actor, session, body.request_id, body.expected_revision
        )
    )


@router.post("/skills/imports/github")
async def import_github(request: Request, project: UUID) -> Json:
    body, actor = await _paired_body(request, project, GithubImport)
    return await _call(
        _service(request).import_github(
            project,
            actor,
            body.request_id,
            body.root,
            tuple(body.attempts),
            body.publisher_claim,
        )
    )


@router.post("/skills/imports/project")
async def import_project(request: Request, project: UUID) -> Json:
    body, actor = await _paired_body(request, project, ProjectImport)
    return await _call(
        _service(request).discover_project(
            project, actor, body.request_id, body.snapshot, body.directory
        )
    )


# ------------------------------------------------------------------ trust (terminal-only)


@router.post("/skills/versions/{version}/trust")
async def trust_version(request: Request, project: UUID, version: UUID) -> Json:
    body, actor = await _terminal_body(request, project, Trust)
    return await _call(
        _service(request).trust(
            project,
            actor,
            version,
            body.request_id,
            body.decision,
            body.closure_digest,
            body.expected_revision,
            body.note,
        )
    )


@router.post("/skills/versions/{version}/revoke")
async def revoke_version(request: Request, project: UUID, version: UUID) -> Json:
    body, actor = await _terminal_body(request, project, Revoke)
    return await _call(
        _service(request).revoke(
            project,
            actor,
            version,
            body.request_id,
            body.closure_digest,
            body.expected_revision,
            body.note,
        )
    )


# ------------------------------------------------------------------ runs


@router.post("/skill-runs")
async def create_run(request: Request, project: UUID) -> Json:
    body, actor = await _paired_body(request, project, RunCreate)
    plan = (body.plan.plan, body.plan.revision, body.plan.strategy) if body.plan else None
    return await _call(
        _service(request).create_run(
            project,
            actor,
            body.request_id,
            body.version,
            body.closure_digest,
            body.snapshot,
            tuple(body.snapshots),
            dict(body.inputs),
            plan,
        )
    )


@router.get("/skill-runs")
async def list_runs(
    request: Request, project: UUID, cursor: str | None = Cursor, limit: int = Limit
) -> Json:
    _paired(request, project, recovery=True)
    return _page(await _call(_service(request).runs(project, cursor, limit)))


@router.get("/skill-runs/{run}")
async def get_run(request: Request, project: UUID, run: UUID) -> Json:
    _paired(request, project, recovery=True)
    return await _call(_service(request).run(project, run))


@router.get("/skill-runs/{run}/handoffs")
async def run_handoffs(request: Request, project: UUID, run: UUID) -> Json:
    """Conditional Investigator/Plan questions and memory suggestions (never auto-created)."""
    _paired(request, project, recovery=True)
    return await _call(_service(request).handoffs(project, run))


@router.post("/skill-runs/{run}/advance")
async def advance_run(request: Request, project: UUID, run: UUID) -> Json:
    body, actor = await _paired_body(request, project, Advance)
    return await _call(
        _service(request).advance(
            project, actor, run, body.request_id, body.expected_revision, body.link
        )
    )


@router.post("/skill-runs/{run}/cancel")
async def cancel_run(request: Request, project: UUID, run: UUID) -> Json:
    body, actor = await _paired_body(request, project, Cancel)
    return await _call(
        _service(request).cancel(project, actor, run, body.request_id, body.expected_revision)
    )
