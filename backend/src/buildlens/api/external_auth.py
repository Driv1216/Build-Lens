"""Authority for Milestone G routes, companion to ``api/build_sessions.py``.

* Project-paired reads and ordinary mutations reuse the HttpOnly operator session, CSRF token,
  allowed origins and project check. The actor is resolved from the session, never asserted.
* Terminal-only operations (connection grants, trust decisions, policy activation, exceptions
  and CI allowlist changes) require the local operator bearer credential from a terminal. A
  browser session is rejected even when its project pairing is valid; it receives the exact
  confirmation digest of the request so the operator can confirm it in the terminal.
* The local operator is treated as the project owner (``local_operator_is_project_owner``);
  every audit record states that assumption. Enterprise roles are not established.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from hmac import compare_digest
from uuid import UUID

from fastapi import HTTPException, Request

from buildlens.api.build_sessions import COOKIE, browser
from buildlens.application.external_actions import Actor
from buildlens.application.tools import ToolError
from buildlens.domain.external import digest


def enabled(request: Request) -> bool:
    return bool(request.app.state.settings.external_connections_enabled)


@dataclass(frozen=True, slots=True)
class Gate:
    """The independently enabled Milestone G feature a route belongs to. Stage 35 routes use
    :data:`EXTERNAL`; Stage 36 skills use their own gate so local skills stay usable while
    every external control is disabled. Enabling one gate never enables another."""

    enabled: Callable[[Request], bool]
    disabled_code: str


EXTERNAL = Gate(enabled, "EXTERNAL_DISABLED")
REVIEWS = Gate(lambda request: bool(request.app.state.settings.reviews_enabled), "REVIEWS_DISABLED")
"""Stage 37: local reviews work with every external and skills control disabled. Pull request
intake and publication additionally require the Stage 35 controls inside the service."""


def _bearer(request: Request) -> Actor:
    settings = request.app.state.settings
    expected = settings.build_operator_token
    if expected is None or len(expected.get_secret_value()) < 32:
        raise HTTPException(503, {"code": "EXTERNAL_OPERATOR_NOT_CONFIGURED"})
    if request.headers.get("origin") or request.headers.get("sec-fetch-site"):
        raise HTTPException(403, {"code": "EXTERNAL_TERMINAL_AUTH_REQUIRED"})
    supplied = request.headers.get("authorization", "")
    if not compare_digest(supplied.encode(), ("Bearer " + expected.get_secret_value()).encode()):
        raise HTTPException(401, {"code": "EXTERNAL_OPERATOR_REQUIRED"})
    return Actor(channel="terminal", session_digest="terminal")


def paired(
    request: Request, project: UUID, *, recovery: bool = False, gate: Gate = EXTERNAL
) -> Actor:
    """A paired browser session for ``project`` or the terminal operator.

    While Milestone G is disabled only the terminal recovery path remains (reading receipts,
    revoking and reconciling outstanding attempts)."""
    if not gate.enabled(request):
        if recovery and request.headers.get("authorization"):
            return _bearer(request)
        raise HTTPException(503, {"code": gate.disabled_code})
    if request.headers.get("authorization"):
        return _bearer(request)
    token = request.cookies.get(COOKIE)
    if not token:
        raise HTTPException(401, {"code": "EXTERNAL_OPERATOR_REQUIRED", "kind": "expired_pairing"})
    browser(request)
    try:
        request.app.state.build_sessions.authorize(
            token,
            project=project,
            csrf=request.headers.get("x-build-csrf"),
            mutation=request.method not in {"GET", "HEAD"},
        )
    except ToolError as error:
        status = 403 if error.code == "BUILD_CSRF_REQUIRED" else 401
        raise HTTPException(
            status, {"code": error.code, "kind": "expired_pairing" if status == 401 else "denial"}
        ) from None
    session = hashlib.sha256(b"buildlens-external-session\0" + token.encode()).hexdigest()
    return Actor(channel="paired_browser", session_digest=session)


def terminal(request: Request, project: UUID, *, gate: Gate = EXTERNAL) -> Actor:
    """Terminal-only. A valid paired browser session is refused (it may only preview)."""
    if not gate.enabled(request):
        raise HTTPException(503, {"code": gate.disabled_code})
    if request.headers.get("authorization") and not request.cookies.get(COOKIE):
        return _bearer(request)
    paired(request, project, gate=gate)
    raise HTTPException(
        403, {"code": "EXTERNAL_TERMINAL_AUTH_REQUIRED", "kind": "terminal_auth_required"}
    )


def confirmation_digest(body: object) -> str:
    """The digest a paired browser shows for terminal confirmation of the same request."""
    return digest(body, domain="terminal-confirmation.v1")
