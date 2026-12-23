"""Milestone G Stage 35 HTTP adapter under ``/api/v1/projects/{project}``.

All reads are project-paired. Mutations are JSON only, carry a request ID (and an expected
revision or exact digest) and resolve the actor from the session. Responses, including errors,
are ``no-store``. Uncertain delivery returns the attempt ID. These prefixes are excluded from
automatic trace capture; the OAuth callback validates single-use state and returns no private
data, and its access-log line is redacted.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable
from datetime import UTC, datetime
from typing import Literal, TypeVar, cast
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import SQLAlchemyError

from buildlens.api.external_auth import confirmation_digest, paired, terminal
from buildlens.api.external_schemas import (
    Approve,
    Authorize,
    CatalogReview,
    CIApprove,
    CIProfileCreate,
    ConnectionCreate,
    Revision,
)
from buildlens.application.external_actions import (
    Actor,
    CatalogDecision,
    ConnectionRequest,
    ExternalService,
)
from buildlens.application.external_ports import Page
from buildlens.domain.external import CIExecutionProfile, ExternalError, Json, PreviewRequest
from buildlens.infrastructure.external_mcp import sdk_status
from buildlens.infrastructure.external_runtime import external_runtime

router = APIRouter(prefix="/api/v1/projects/{project}", tags=["integrations"])
callbacks = APIRouter(prefix="/api/v1/integrations/oauth", tags=["integrations"])
B = TypeVar("B", bound=BaseModel)
R = TypeVar("R")
_BODY_LIMIT = 256 * 1024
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


class _RedactCallbacks(logging.Filter):
    """Never log OAuth callback query strings (code, state, issuer)."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if (
            isinstance(args, tuple)
            and len(args) >= 3
            and isinstance(args[2], str)
            and (args[2].startswith("/api/v1/integrations/oauth/"))
        ):
            record.args = (*args[:2], args[2].split("?", 1)[0], *args[3:])
        return True


logging.getLogger("uvicorn.access").addFilter(_RedactCallbacks())


def _service(request: Request) -> ExternalService:
    return external_runtime(request.app.state).service


def _http(error: ExternalError) -> HTTPException:
    detail: dict[str, object] = {
        "code": error.code,
        "kind": error.kind,
        "message": error.code.replace("_", " ").capitalize(),
    }
    if error.attempt is not None:
        detail["attempt"] = str(error.attempt)
    headers = {"Retry-After": str(int(error.retry_after))} if error.retry_after else None
    return HTTPException(STATUS.get(error.kind, 409), detail, headers=headers)


async def _call(work: Awaitable[R]) -> R:
    try:
        return await work
    except ExternalError as error:
        raise _http(error) from None
    except SQLAlchemyError:
        raise HTTPException(
            503, {"code": "EXTERNAL_PERSISTENCE_UNAVAILABLE", "kind": "unavailable"}
        ) from None


async def _raw(request: Request) -> bytes:
    data = bytearray()
    try:
        async with asyncio.timeout(5):
            async for part in request.stream():
                if len(data) + len(part) > _BODY_LIMIT:
                    raise HTTPException(
                        413, {"code": "EXTERNAL_REQUEST_TOO_LARGE", "kind": "exhausted_budget"}
                    )
                data.extend(part)
    except TimeoutError:
        raise HTTPException(408, {"code": "EXTERNAL_REQUEST_DEADLINE", "kind": "invalid"}) from None
    return bytes(data)


def _parse(raw: bytes, schema: type[B]) -> B:
    try:
        return cast(B, schema.model_validate_json(raw))
    except ValidationError:
        raise HTTPException(422, {"code": "EXTERNAL_REQUEST_INVALID", "kind": "invalid"}) from None


async def _paired_body(
    request: Request, project: UUID, schema: type[B], *, recovery: bool = False
) -> tuple[B, Actor]:
    actor = paired(request, project, recovery=recovery)
    return _parse(await _raw(request), schema), actor


async def _terminal_body(request: Request, project: UUID, schema: type[B]) -> tuple[B, Actor]:
    """Terminal-only mutation. A paired browser is refused but receives the exact digest of
    the parsed request, so the operator can confirm the same request from the terminal."""
    raw = await _raw(request)
    try:
        actor = terminal(request, project)
    except HTTPException as error:
        detail = error.detail
        if (
            error.status_code == 403
            and isinstance(detail, dict)
            and (detail.get("kind") == "terminal_auth_required")
        ):
            body = _parse(raw, schema)
            detail["confirmation_digest"] = confirmation_digest(body.model_dump(mode="json"))
        raise
    return _parse(raw, schema), actor


def _page(page: Page) -> Json:
    return {"items": list(page.items), "cursor": page.cursor}


Cursor = Query(default=None, max_length=512)
Limit = Query(default=25, ge=1, le=100)


# ----------------------------------------------------------------------- status


@router.get("/integrations/profiles")
async def profiles(request: Request, project: UUID) -> list[Json]:
    paired(request, project)
    return _service(request).profiles()


@router.get("/integrations/status")
async def status(request: Request, project: UUID) -> Json:
    paired(request, project, recovery=True)
    settings = request.app.state.settings
    runtime = external_runtime(request.app.state)
    return {
        "connections_enabled": settings.external_connections_enabled,
        "writes_enabled": settings.external_writes_enabled,
        "ci_enabled": settings.external_ci_enabled,
        "review_publication_enabled": settings.external_review_publication_enabled,
        "secret_store": runtime.secrets.name,
        "secret_store_available": runtime.secrets.available(),
        "mcp_sdk": sdk_status(),
        "operator_trust": "local_operator_is_project_owner",
        "permits": {
            "minted": runtime.permits.minted,
            "redeemed": runtime.permits.redeemed,
            "refused": runtime.permits.refused,
        },
    }


# ------------------------------------------------------------------ connections


@router.post("/connections")
async def create_connection(request: Request, project: UUID) -> Json:
    body, actor = await _terminal_body(request, project, ConnectionCreate)
    return await _call(
        _service(request).create_connection(
            project,
            actor,
            ConnectionRequest(
                request_id=body.request_id,
                provider=body.provider,
                origin=body.origin,
                resource=body.resource,
                tenant=body.tenant,
                credential_ref=body.credential_ref,
                installation_credential_ref=body.installation_credential_ref,
                oauth=body.oauth,
                scopes=tuple(body.scopes),
            ),
        )
    )


@router.get("/connections")
async def list_connections(
    request: Request, project: UUID, cursor: str | None = Cursor, limit: int = Limit
) -> Json:
    paired(request, project, recovery=True)
    return _page(await _call(_service(request).connections(project, cursor, limit)))


@router.get("/connections/{connection}")
async def get_connection(request: Request, project: UUID, connection: UUID) -> Json:
    paired(request, project, recovery=True)
    return await _call(_service(request).connection(project, connection))


@router.post("/connections/{connection}/authorize")
async def authorize_connection(request: Request, project: UUID, connection: UUID) -> Json:
    body, actor = await _terminal_body(request, project, Authorize)
    return await _call(
        _service(request).begin_oauth(project, actor, connection, body.expected_revision)
    )


@router.post("/connections/{connection}/discover")
async def discover(request: Request, project: UUID, connection: UUID) -> Json:
    body, actor = await _paired_body(request, project, Revision)
    return await _call(
        _service(request).discover(
            project, actor, connection, body.expected_revision, body.request_id
        )
    )


@router.post("/connections/{connection}/revoke")
async def revoke(request: Request, project: UUID, connection: UUID) -> Json:
    body, actor = await _paired_body(request, project, Revision, recovery=True)
    return await _call(
        _service(request).revoke(
            project, actor, connection, body.expected_revision, body.request_id
        )
    )


@router.get("/connections/{connection}/catalog")
async def catalog(request: Request, project: UUID, connection: UUID) -> Json:
    paired(request, project, recovery=True)
    return await _call(_service(request).catalog(project, connection))


@router.post("/connections/{connection}/catalog/review")
async def review_catalog(request: Request, project: UUID, connection: UUID) -> Json:
    body, actor = await _terminal_body(request, project, CatalogReview)
    decisions = tuple(
        CatalogDecision(item.entry, item.entry_digest, item.decision, item.note)
        for item in body.decisions
    )
    return await _call(
        _service(request).review_catalog(
            project, actor, connection, body.expected_revision, decisions, body.request_id
        )
    )


# ------------------------------------------------------------------ CI profiles


@router.post("/ci-profiles")
async def propose_ci_profile(request: Request, project: UUID) -> Json:
    body, actor = await _paired_body(request, project, CIProfileCreate)
    data = body.model_dump(mode="python", exclude={"request_id"})
    try:
        profile = CIExecutionProfile(
            id=uuid4(),
            project=project,
            created_at=datetime.now(UTC),
            review_status="proposed",
            **data,
        )
    except ValidationError:
        raise HTTPException(
            422, {"code": "EXTERNAL_CI_PROFILE_INVALID", "kind": "invalid"}
        ) from None
    return await _call(
        _service(request).propose_ci_profile(project, actor, profile, body.request_id)
    )


@router.get("/ci-profiles")
async def list_ci_profiles(
    request: Request, project: UUID, cursor: str | None = Cursor, limit: int = Limit
) -> Json:
    paired(request, project, recovery=True)
    return _page(await _call(_service(request).ci_profiles(project, cursor, limit)))


@router.post("/ci-profiles/{profile}/approve")
async def approve_ci_profile(request: Request, project: UUID, profile: UUID) -> Json:
    body, actor = await _terminal_body(request, project, CIApprove)
    return await _call(
        _service(request).approve_ci_profile(
            project,
            actor,
            profile,
            body.profile_digest,
            body.expected_revision,
            body.request_id,
        )
    )


# ---------------------------------------------------- previews, approval, attempts


@router.post("/external/previews")
async def create_preview(request: Request, project: UUID) -> Json:
    body, actor = await _paired_body(request, project, PreviewRequest)
    return await _call(_service(request).preview(project, actor, body))


@router.get("/external/previews/{preview}")
async def get_preview(request: Request, project: UUID, preview: UUID) -> Json:
    paired(request, project, recovery=True)
    return await _call(_service(request).get_preview(project, preview))


@router.post("/external/previews/{preview}/approve")
async def approve_preview(request: Request, project: UUID, preview: UUID) -> Json:
    body, actor = await _paired_body(request, project, Approve)
    return await _call(
        _service(request).approve(project, actor, preview, body.preview_digest, body.request_id)
    )


@router.post("/external/attempts/{attempt}/reconcile")
async def reconcile(request: Request, project: UUID, attempt: UUID) -> Json:
    body, actor = await _paired_body(request, project, Revision, recovery=True)
    return await _call(
        _service(request).reconcile(
            project, actor, attempt, body.expected_revision, body.request_id
        )
    )


@router.get("/external/attempts/{attempt}")
async def get_attempt(request: Request, project: UUID, attempt: UUID) -> Json:
    paired(request, project, recovery=True)
    return await _call(_service(request).attempt(project, attempt))


@router.get("/external/attempts")
async def list_attempts(
    request: Request, project: UUID, cursor: str | None = Cursor, limit: int = Limit
) -> Json:
    paired(request, project, recovery=True)
    return _page(await _call(_service(request).attempts(project, cursor, limit)))


@router.get("/external/audit")
async def audit(
    request: Request, project: UUID, cursor: str | None = Cursor, limit: int = Limit
) -> Json:
    paired(request, project, recovery=True)
    return _page(await _call(_service(request).audit(project, cursor, limit)))


# ---------------------------------------------------------------- OAuth callback

_PAGE = (
    "<!doctype html><meta charset=utf-8><title>BuildLens</title>"
    "<p>{message}</p><p>You can close this window and return to the terminal.</p>"
)


async def _complete(request: Request, route: Literal["standard", "legacy"]) -> HTMLResponse:
    if not request.app.state.settings.external_connections_enabled:
        return HTMLResponse(_PAGE.format(message="Integrations are disabled."), status_code=503)
    params = request.query_params
    if "error" in params:
        return HTMLResponse(_PAGE.format(message="Authorization was not granted."), status_code=400)
    state, code = params.get("state", ""), params.get("code", "")
    try:
        await _service(request).complete_oauth(state, code, params.get("iss"), route)
    except ExternalError as error:
        return HTMLResponse(
            _PAGE.format(message="Authorization failed: " + error.code.replace("_", " ").lower()),
            status_code=STATUS.get(error.kind, 409),
        )
    except SQLAlchemyError:
        return HTMLResponse(
            _PAGE.format(message="Authorization could not be recorded."), status_code=503
        )
    return HTMLResponse(_PAGE.format(message="Authorization recorded."))


@callbacks.get("/callback", response_class=HTMLResponse)
async def oauth_callback(request: Request) -> HTMLResponse:
    return await _complete(request, "standard")


@callbacks.get("/callback/legacy", response_class=HTMLResponse)
async def oauth_callback_legacy(request: Request) -> HTMLResponse:
    """Distinct redirect URI for a permitted legacy issuer without issuer identification."""
    return await _complete(request, "legacy")
