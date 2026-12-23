"""Milestone G Stage 37 HTTP adapter under ``/api/v1/projects/{project}``.

``/reviews`` and ``/review-policies`` use their own :data:`~buildlens.api.external_auth.REVIEWS`
gate, so local reviews work with every external and skills control disabled. All reads are
project-paired. Mutations are JSON only, carry a request ID and an expected revision or exact
digest, and resolve the actor from the session. Policy activation and exception approval are
terminal-only: a paired browser receives ``403`` with the exact confirmation digest of its
request so the operator can confirm it in the terminal. Responses, including errors, are
``no-store`` and both prefixes are excluded from automatic trace capture
(``api/trace_capture.py``).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from typing import Literal, TypeVar, cast
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import SQLAlchemyError

from buildlens.api.external_auth import REVIEWS, confirmation_digest, paired, terminal
from buildlens.api.reviews_schemas import (
    ExceptionActivate,
    ExceptionPropose,
    PolicyActivate,
    PolicyPropose,
    PublicationApprove,
    PublicationPreview,
    PublicationReconcile,
    ReviewCreate,
)
from buildlens.application.external_actions import Actor
from buildlens.application.external_ports import Page
from buildlens.application.reviews_service import ReviewService
from buildlens.domain.external import ExternalError, Json
from buildlens.infrastructure.reviews_runtime import reviews_runtime

router = APIRouter(prefix="/api/v1/projects/{project}", tags=["reviews"])
B = TypeVar("B", bound=BaseModel)
R = TypeVar("R")
_BODY_LIMIT = 320 * 1024
"""A Stage 16 patch (256 KiB) plus its JSON envelope."""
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


def _service(request: Request) -> ReviewService:
    return reviews_runtime(request.app.state).service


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
            503, {"code": "REVIEW_PERSISTENCE_UNAVAILABLE", "kind": "unavailable"}
        ) from None


async def _raw(request: Request, limit: int = _BODY_LIMIT) -> bytes:
    data = bytearray()
    try:
        async with asyncio.timeout(10):
            async for part in request.stream():
                if len(data) + len(part) > limit:
                    raise HTTPException(
                        413, {"code": "REVIEW_REQUEST_TOO_LARGE", "kind": "exhausted_budget"}
                    )
                data.extend(part)
    except TimeoutError:
        raise HTTPException(408, {"code": "REVIEW_REQUEST_DEADLINE", "kind": "invalid"}) from None
    return bytes(data)


def _parse(raw: bytes, schema: type[B]) -> B:
    try:
        return cast(B, schema.model_validate_json(raw))
    except ValidationError:
        raise HTTPException(422, {"code": "REVIEW_REQUEST_INVALID", "kind": "invalid"}) from None


def _paired(request: Request, project: UUID) -> Actor:
    return paired(request, project, gate=REVIEWS)


async def _paired_body(request: Request, project: UUID, schema: type[B]) -> tuple[B, Actor]:
    actor = _paired(request, project)
    return _parse(await _raw(request), schema), actor


async def _terminal_body(request: Request, project: UUID, schema: type[B]) -> tuple[B, Actor]:
    """Terminal-only mutation. A paired browser is refused but receives the exact digest of
    the parsed request for terminal confirmation of the identical request."""
    raw = await _raw(request)
    try:
        actor = terminal(request, project, gate=REVIEWS)
    except HTTPException as error:
        detail = error.detail
        if (
            error.status_code == 403
            and isinstance(detail, dict)
            and (detail.get("kind") == "terminal_auth_required")
        ):
            body = _parse(raw, schema)
            detail["code"] = "REVIEW_TERMINAL_AUTH_REQUIRED"
            detail["confirmation_digest"] = confirmation_digest(body.model_dump(mode="json"))
        raise
    return _parse(raw, schema), actor


def _page(page: Page) -> Json:
    return {"items": list(page.items), "cursor": page.cursor}


Cursor = Query(default=None, max_length=512)
Limit = Query(default=25, ge=1, le=100)
ChildLimit = Query(default=100, ge=1, le=500)


# ------------------------------------------------------------------ reviews


@router.post("/reviews")
async def create_review(request: Request, project: UUID) -> Json:
    body, actor = await _paired_body(request, project, ReviewCreate)
    return await _call(
        _service(request).create_review(
            project,
            actor,
            body.request_id,
            body.origin,
            series=body.series,
            matcher_mode=body.matcher_mode,
            cursor=body.cursor,
            model_pass=body.model_pass,
        )
    )


@router.get("/reviews")
async def list_reviews(
    request: Request, project: UUID, cursor: str | None = Cursor, limit: int = Limit
) -> Json:
    _paired(request, project)
    return _page(await _call(_service(request).reviews(project, cursor, limit)))


@router.get("/reviews/audit")
async def review_audit(
    request: Request, project: UUID, cursor: str | None = Cursor, limit: int = Limit
) -> Json:
    _paired(request, project)
    return _page(await _call(_service(request).audit(project, cursor, limit)))


@router.get("/reviews/findings/{finding}")
async def get_finding(request: Request, project: UUID, finding: UUID) -> Json:
    _paired(request, project)
    return await _call(_service(request).finding(project, finding))


@router.get("/reviews/publications/{publication}")
async def get_publication(request: Request, project: UUID, publication: UUID) -> Json:
    _paired(request, project)
    return await _call(_service(request).publication(project, publication))


@router.post("/reviews/publications/{publication}/approve")
async def approve_publication(request: Request, project: UUID, publication: UUID) -> Json:
    """Human approval of the exact previewed, commit-pinned publication."""
    body, actor = await _paired_body(request, project, PublicationApprove)
    return await _call(
        _service(request).approve_publication(
            project,
            actor,
            publication,
            body.request_id,
            body.digest,
            body.expected_revision,
        )
    )


@router.post("/reviews/publications/{publication}/reconcile")
async def reconcile_publication(request: Request, project: UUID, publication: UUID) -> Json:
    body, actor = await _paired_body(request, project, PublicationReconcile)
    return await _call(
        _service(request).reconcile_publication(
            project,
            actor,
            publication,
            body.request_id,
            body.expected_revision,
        )
    )


@router.get("/reviews/{review}")
async def get_review(request: Request, project: UUID, review: UUID) -> Json:
    _paired(request, project)
    return await _call(_service(request).review(project, review))


@router.get("/reviews/{review}/paths")
async def review_paths(
    request: Request,
    project: UUID,
    review: UUID,
    after: int = Query(default=-1, ge=-1),
    limit: int = ChildLimit,
    status: Literal[
        "added", "removed", "modified", "renamed", "binary", "generated", "excluded", "unavailable"
    ]
    | None = Query(default=None),
) -> Json:
    _paired(request, project)
    return await _call(_service(request).paths(project, review, after, limit, status))


@router.get("/reviews/{review}/declarations")
async def review_declarations(
    request: Request,
    project: UUID,
    review: UUID,
    after: str = Query(default="", max_length=64, pattern=r"^[0-9a-f]{0,64}$"),
    limit: int = ChildLimit,
    side: Literal["base", "head"] | None = Query(default=None),
) -> Json:
    _paired(request, project)
    return await _call(_service(request).declarations(project, review, after, limit, side))


@router.get("/reviews/{review}/matches")
async def review_matches(
    request: Request,
    project: UUID,
    review: UUID,
    after: int = Query(default=-1, ge=-1),
    limit: int = ChildLimit,
    kind: str | None = Query(default=None, max_length=40, pattern=r"^[a-z_]+$"),
) -> Json:
    _paired(request, project)
    return await _call(_service(request).matches(project, review, after, limit, kind))


@router.get("/reviews/{review}/findings")
async def review_findings(
    request: Request,
    project: UUID,
    review: UUID,
    include_unsupported: bool = Query(default=False),
) -> Json:
    _paired(request, project)
    return await _call(_service(request).findings(project, review, include_unsupported))


@router.post("/reviews/{review}/publications")
async def preview_publication(request: Request, project: UUID, review: UUID) -> Json:
    """Render and bind a publication preview; nothing is sent until approval."""
    body, actor = await _paired_body(request, project, PublicationPreview)
    return await _call(
        _service(request).preview_publication(
            project,
            actor,
            body.request_id,
            review,
            body.event,
            tuple(body.findings) if body.findings is not None else None,
        )
    )


# ------------------------------------------------------------------ policies


@router.post("/review-policies")
async def propose_policy(request: Request, project: UUID) -> Json:
    body, actor = await _paired_body(request, project, PolicyPropose)
    return await _call(
        _service(request).propose_policy(
            project,
            actor,
            body.request_id,
            dict(body.body),
            body.effective_at,
        )
    )


@router.get("/review-policies")
async def list_policies(
    request: Request, project: UUID, cursor: str | None = Cursor, limit: int = Limit
) -> Json:
    _paired(request, project)
    return _page(await _call(_service(request).policies(project, cursor, limit)))


@router.get("/review-policies/active")
async def active_policy(request: Request, project: UUID) -> Json:
    _paired(request, project)
    return await _call(_service(request).active_policy(project))


@router.get("/review-policies/exceptions")
async def list_exceptions(
    request: Request, project: UUID, policy: UUID | None = Query(default=None)
) -> Json:
    _paired(request, project)
    return await _call(_service(request).exceptions(project, policy))


@router.post("/review-policies/exceptions")
async def propose_exception(request: Request, project: UUID) -> Json:
    body, actor = await _paired_body(request, project, ExceptionPropose)
    return await _call(
        _service(request).propose_exception(
            project,
            actor,
            body.request_id,
            body.finding,
            body.reason,
            body.expires_at,
        )
    )


@router.post("/review-policies/exceptions/{exception}/activate")
async def activate_exception(request: Request, project: UUID, exception: UUID) -> Json:
    body, actor = await _terminal_body(request, project, ExceptionActivate)
    return await _call(
        _service(request).activate_exception(
            project,
            actor,
            exception,
            body.request_id,
            body.digest,
            body.expected_revision,
        )
    )


@router.get("/review-policies/{policy}")
async def get_policy(request: Request, project: UUID, policy: UUID) -> Json:
    _paired(request, project)
    return await _call(_service(request).policy(project, policy))


@router.get("/review-policies/{policy}/preview")
async def preview_policy(
    request: Request,
    project: UUID,
    policy: UUID,
    limit: int = Query(default=10, ge=1, le=20),
) -> Json:
    """Dry run on retained reviews; historical verdicts are never modified."""
    _paired(request, project)
    return await _call(_service(request).preview_policy(project, policy, limit))


@router.post("/review-policies/{policy}/activate")
async def activate_policy(request: Request, project: UUID, policy: UUID) -> Json:
    body, actor = await _terminal_body(request, project, PolicyActivate)
    return await _call(
        _service(request).activate_policy(
            project,
            actor,
            policy,
            body.request_id,
            body.digest,
            body.expected_revision,
        )
    )
