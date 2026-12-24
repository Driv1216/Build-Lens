"""One log line for each unexpected error, and the identifier that links a response to it.

A line holds the error types and code locations only. Messages, arguments, request bodies and
source lines are left out, because any of them can contain repository content or credentials.
"""

from __future__ import annotations

import json
import logging
from traceback import walk_tb
from uuid import uuid4

from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.types import ASGIApp, Message, Receive, Scope, Send

log = logging.getLogger("buildlens.incidents")
_ATTRIBUTE = "__buildlens_incident__"
MAX_FRAMES = 12


def frames(error: BaseException) -> list[tuple[str, str, int]]:
    """(module, function, line) from the outermost call to the one that raised."""
    return [
        (frame.f_globals.get("__name__", "?"), frame.f_code.co_qualname, line)
        for frame, line in walk_tb(error.__traceback__)
    ]


def _describe(error: BaseException) -> dict[str, object]:
    trace = frames(error)
    ours = [item for item in trace if item[0].split(".")[0] == "buildlens"]
    value: dict[str, object] = {
        "type": f"{type(error).__module__}.{type(error).__qualname__}",
        "location": "{}:{}:{}".format(*(ours or trace or [("?", "?", 0)])[-1]),
        "path": ["{}:{}:{}".format(*item) for item in ours[-MAX_FRAMES:]],
    }
    if trace and ours and trace[-1] != ours[-1]:
        value["raised_in"] = "{}:{}:{}".format(*trace[-1])
    state = getattr(getattr(error, "orig", None), "sqlstate", None)
    if isinstance(state, str):
        value["sqlstate"] = state
    if isinstance(error, ValidationError):
        value["model"] = error.title
        value["errors"] = sorted({item["type"] for item in error.errors(include_input=False)})
    return value


def record(error: BaseException, method: str, route: str) -> str:
    """Log the error once and return its incident id. Recording it again returns the same id."""
    known = getattr(error, _ATTRIBUTE, None)
    if isinstance(known, str):
        return known
    incident = uuid4().hex
    entry: dict[str, object] = {
        "incident_id": incident,
        "method": method,
        "route": route,
        **_describe(error),
    }
    causes: list[dict[str, object]] = []
    cause = error.__cause__ or error.__context__
    while cause is not None and len(causes) < 4:
        causes.append(_describe(cause))
        cause = cause.__cause__ or cause.__context__
    if causes:
        entry["causes"] = causes
    try:
        setattr(error, _ATTRIBUTE, incident)
    except (AttributeError, TypeError):
        entry["repeatable"] = True
    log.error(json.dumps(entry, sort_keys=True))
    return incident


def route_of(scope: Scope) -> str:
    """The matched route template. A raw path may hold identifiers, so it is never logged."""
    return str(getattr(scope.get("route"), "path", None) or "unmatched")


def response(status: int, code: str, message: str, incident: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"detail": {"code": code, "message": message, "incident_id": incident}},
        headers={"Cache-Control": "no-store"},
    )


class Incidents:
    """Answers an otherwise unhandled exception with a JSON 500 and logs it.

    Added twice: innermost, so the response still passes through the CORS and no-store layers, and
    outermost, for failures in those layers. It does not re-raise, because the server would log the
    exception again with its message and source lines.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def forward(message: Message) -> None:
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self.app(scope, receive, forward)
        except Exception as error:
            incident = record(error, scope["method"], route_of(scope))
            if started:
                # The status line is gone; only an error closes the connection as incomplete.
                broken = RuntimeError(f"Response interrupted; incident {incident}")
                setattr(broken, _ATTRIBUTE, incident)
                raise broken from None
            await response(500, "INTERNAL_ERROR", "Operation failed unexpectedly.", incident)(
                scope, receive, send
            )
