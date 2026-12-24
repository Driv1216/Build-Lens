"""Fail-closed HTTP policy for the loopback API.

Every rule applies to every route by default, so a new router is covered without being listed:

* a mutation must carry ``application/json`` (which forces a CORS preflight in browsers);
* a mutation with an ``Origin`` header must come from an allowed local origin;
* any request a browser labels ``Sec-Fetch-Site: cross-site`` is refused, except the OAuth
  callback, which a provider reaches by redirect;
* every API response is ``no-store``: they carry source, prompts, evidence or operator state.

By default this is a browser boundary, not authentication. Another process running as the same
user can still reach the loopback API; operator-gated routes add their own credential checks.

With ``api_pairing_required`` every request except the ones in ``UNPAIRED`` also needs the operator
bearer credential or a paired operator session. A session reaches only its own project's routes and
must send its CSRF token with a mutation. Route-level checks still apply on top.
"""

from collections.abc import Awaitable, Callable
from hmac import compare_digest
from uuid import UUID

from fastapi import Request
from fastapi.responses import JSONResponse, Response

from buildlens.application.tools import ToolError

ALLOWED_ORIGINS = ("http://localhost:5173", "http://127.0.0.1:5173")
ALLOWED_HOSTS = ("localhost", "127.0.0.1", "testserver")
MUTATIONS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
API_PREFIX = "/api/v1/"
# The only route a third-party site may navigate a browser to. It is state-bound and single-use.
CROSS_SITE_PATHS = ("/api/v1/integrations/oauth/callback",)

# Requests strict mode admits without a credential. Issuing a pairing code checks the bearer
# itself and activating one consumes a single-use code.
UNPAIRED = frozenset(
    {
        ("GET", "/api/v1/health"),
        ("POST", "/api/v1/build-sessions/pair"),
        ("POST", "/api/v1/build-sessions/activate"),
        ("GET", "/api/v1/integrations/oauth/callback"),
        ("GET", "/api/v1/integrations/oauth/callback/legacy"),
    }
)
OPERATOR_COOKIE = "buildlens_operator"
_PROJECTS = API_PREFIX + "projects/"


def _refuse(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"detail": {"code": code, "message": message}},
        headers={"Cache-Control": "no-store"},
    )


def refusal(request: Request) -> JSONResponse | None:
    """Return the refusal for a request that violates the policy, or None."""
    path = request.url.path
    if request.method in MUTATIONS:
        origin = request.headers.get("origin")
        if origin and origin not in ALLOWED_ORIGINS:
            return _refuse(403, "ORIGIN_NOT_ALLOWED", "Mutation origin is not allowed.")
        media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if media_type != "application/json":
            return _refuse(415, "JSON_REQUIRED", "Mutation requires JSON.")
    if (
        path.startswith(API_PREFIX)
        and request.headers.get("sec-fetch-site") == "cross-site"
        and not path.startswith(CROSS_SITE_PATHS)
    ):
        return _refuse(403, "CROSS_SITE_NOT_ALLOWED", "Cross-site requests are not allowed.")
    return None


def _bearer(request: Request) -> bool:
    expected = request.app.state.settings.build_operator_token
    secret = expected.get_secret_value() if expected is not None else ""
    supplied = request.headers.get("authorization", "")
    return len(secret) >= 32 and compare_digest(supplied.encode(), f"Bearer {secret}".encode())


def _session(request: Request) -> str | None:
    """Return the refusal code for the paired session on this request, or None when it is valid."""
    path = request.scope["path"]
    try:
        # The path decides the scope exactly as the route will parse it; anything else is refused.
        segment = path.removeprefix(_PROJECTS).partition("/")[0]
        project = UUID(segment) if path.startswith(_PROJECTS) and segment else None
        request.app.state.build_sessions.authorize(
            request.cookies.get(OPERATOR_COOKIE, ""),
            project=project,
            csrf=request.headers.get("x-build-csrf"),
            mutation=request.method not in {"GET", "HEAD"},
        )
    except ValueError:
        return "API_PAIRING_REQUIRED"
    except ToolError as error:
        return error.code if error.code == "BUILD_CSRF_REQUIRED" else "API_PAIRING_REQUIRED"
    return None


def unpaired(request: Request) -> JSONResponse | None:
    """Return the strict-mode refusal, or None when the mode is off or the caller is paired."""
    settings = getattr(request.app.state, "settings", None)
    if settings is None or not settings.api_pairing_required:
        return None
    # A preflight cannot carry credentials and never reaches a route.
    if request.method == "OPTIONS" or (request.method, request.scope["path"]) in UNPAIRED:
        return None
    if request.headers.get("authorization"):
        code = None if _bearer(request) else "API_PAIRING_REQUIRED"
    else:
        code = _session(request)
    if code is None:
        return None
    if code == "BUILD_CSRF_REQUIRED":
        return _refuse(403, code, "Paired mutations must carry the session CSRF token.")
    return _refuse(401, code, "Pair this browser or send the operator credential.")


async def enforce(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    rejected = refusal(request) or unpaired(request)
    if rejected is not None:
        return rejected
    response = await call_next(request)
    if request.url.path.startswith(API_PREFIX):
        response.headers["Cache-Control"] = "no-store"
    return response
