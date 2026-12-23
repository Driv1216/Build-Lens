"""Fail-closed HTTP policy for the loopback API.

Every rule applies to every route by default, so a new router is covered without being listed:

* a mutation must carry ``application/json`` (which forces a CORS preflight in browsers);
* a mutation with an ``Origin`` header must come from an allowed local origin;
* any request a browser labels ``Sec-Fetch-Site: cross-site`` is refused, except the OAuth
  callback, which a provider reaches by redirect;
* every API response is ``no-store``: they carry source, prompts, evidence or operator state.

This is a browser boundary, not authentication. Another process running as the same user can
still reach the loopback API; operator-gated routes add their own credential checks.
"""

from collections.abc import Awaitable, Callable

from fastapi import Request
from fastapi.responses import JSONResponse, Response

ALLOWED_ORIGINS = ("http://localhost:5173", "http://127.0.0.1:5173")
ALLOWED_HOSTS = ("localhost", "127.0.0.1", "testserver")
MUTATIONS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
API_PREFIX = "/api/v1/"
# The only route a third-party site may navigate a browser to. It is state-bound and single-use.
CROSS_SITE_PATHS = ("/api/v1/integrations/oauth/callback",)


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


async def enforce(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    rejected = refusal(request)
    if rejected is not None:
        return rejected
    response = await call_next(request)
    if request.url.path.startswith(API_PREFIX):
        response.headers["Cache-Control"] = "no-store"
    return response
