"""Local operator pairing. The browser receives a scoped cookie and a CSRF token."""

from hmac import compare_digest
from time import monotonic
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import Field

from buildlens.api.planning_routes import _body, _error
from buildlens.application.build_sessions import Session
from buildlens.application.tools import ToolError
from buildlens.domain.tools import Contract

router = APIRouter(prefix="/api/v1/build-sessions", tags=["build-sessions"])
COOKIE = "buildlens_operator"
COOKIE_PATH = "/api/v1"
ORIGINS = {"http://localhost:5173", "http://127.0.0.1:5173"}


def _external_pairing(settings: object, pairing: bool) -> bool:
    """Milestone G pairing opens only session management, never Build or knowledge routes."""
    return pairing and bool(
        getattr(settings, "external_connections_enabled", False)
        or getattr(settings, "skills_enabled", False)
        or getattr(settings, "reviews_enabled", False)
        or getattr(settings, "api_pairing_required", False)
    )


def operator(request: Request, *, observatory: bool = False, pairing: bool = False) -> None:
    settings = request.app.state.settings
    expected = settings.build_operator_token
    if (
        not (
            settings.build_enabled
            or settings.knowledge_enabled
            or (observatory and settings.observability_enabled)
            or _external_pairing(settings, pairing)
        )
        or expected is None
    ):
        raise HTTPException(503, {"code": "BUILD_DISABLED"})
    if request.headers.get("origin") or request.headers.get("sec-fetch-site"):
        raise HTTPException(403, {"code": "BUILD_TERMINAL_SESSION_REQUIRED"})
    secret = expected.get_secret_value()
    supplied = request.headers.get("authorization", "")
    if len(secret) < 32 or not compare_digest(supplied.encode(), ("Bearer " + secret).encode()):
        raise HTTPException(401, {"code": "BUILD_OPERATOR_REQUIRED"})


def browser(request: Request) -> None:
    origin = request.headers.get("origin")
    if origin is not None and origin not in ORIGINS:
        raise HTTPException(403, {"code": "BUILD_ORIGIN_DENIED"})
    if request.headers.get("sec-fetch-site") not in {None, "same-origin", "none"}:
        raise HTTPException(403, {"code": "BUILD_CROSS_SITE_DENIED"})


def authorize(
    request: Request,
    project: UUID | None = None,
    *,
    observatory: bool = False,
    pairing: bool = False,
) -> Session | None:
    if request.headers.get("authorization"):
        operator(request, observatory=observatory, pairing=pairing)
        return None
    if not (
        request.app.state.settings.build_enabled
        or request.app.state.settings.knowledge_enabled
        or (observatory and request.app.state.settings.observability_enabled)
        or _external_pairing(request.app.state.settings, pairing)
    ):
        raise HTTPException(503, {"code": "BUILD_DISABLED"})
    if not request.cookies.get(COOKIE):
        raise HTTPException(401, {"code": "BUILD_OPERATOR_REQUIRED"})
    browser(request)
    try:
        session: Session = request.app.state.build_sessions.authorize(
            request.cookies.get(COOKIE, ""),
            project=project,
            csrf=request.headers.get("x-build-csrf"),
            mutation=request.method not in {"GET", "HEAD"},
        )
        return session
    except ToolError as error:
        raise _error(error) from None


class Pair(Contract):
    project: UUID


class Activate(Contract):
    code: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")


@router.post("/pair")
async def pair(request: Request) -> dict[str, object]:
    operator(request, observatory=True, pairing=True)
    payload = await _body(request, Pair)
    try:
        code = request.app.state.build_sessions.issue(payload.project)
    except ToolError as error:
        raise _error(error) from None
    return {"code": code, "project": str(payload.project), "expires_in_seconds": 120}


@router.post("/activate")
async def activate(request: Request, response: Response) -> dict[str, object]:
    if not (
        request.app.state.settings.build_enabled
        or request.app.state.settings.knowledge_enabled
        or request.app.state.settings.observability_enabled
        or _external_pairing(request.app.state.settings, True)
    ):
        raise HTTPException(503, {"code": "BUILD_DISABLED"})
    browser(request)
    payload = await _body(request, Activate)
    try:
        token, session = request.app.state.build_sessions.activate(payload.code)
    except ToolError as error:
        raise _error(error) from None
    response.set_cookie(
        COOKIE,
        token,
        max_age=3600,
        path=COOKIE_PATH,
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
    )
    return {"project": str(session.project), "csrf": session.csrf, "expires_in_seconds": 3600}


@router.get("/current")
async def current(request: Request) -> dict[str, object]:
    session = authorize(request, observatory=True, pairing=True)
    if session is None:
        raise HTTPException(403, {"code": "BUILD_BROWSER_SESSION_REQUIRED"})
    return {
        "project": str(session.project),
        "csrf": session.csrf,
        "expires_in_seconds": max(0, int(session.expires - monotonic())),
    }


@router.post("/revoke")
async def revoke(request: Request, response: Response) -> dict[str, bool]:
    session = authorize(request, observatory=True, pairing=True)
    if session is None:
        raise HTTPException(403, {"code": "BUILD_BROWSER_SESSION_REQUIRED"})
    request.app.state.build_sessions.revoke(
        request.cookies.get(COOKIE, ""), request.headers.get("x-build-csrf", "")
    )
    response.delete_cookie(COOKIE, path=COOKIE_PATH)
    return {"revoked": True}
