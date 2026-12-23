from contextlib import suppress
from uuid import UUID

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from buildlens.application.tracing import Episode, span

# Milestone G private prefixes are excluded before dispatch. Their services emit only explicit
# allowlisted metadata spans (``application/external_trace.py``) and a separate durable audit.
PRIVATE_PREFIXES = frozenset(
    {
        "integrations",
        "connections",
        "external",
        "ci-profiles",
        "skills",
        "skill-runs",
        "reviews",
        "review-policies",
    }
)


class Capture:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        parts = scope.get("path", "").strip("/").split("/")
        if (
            scope["type"] != "http"
            or scope.get("method") != "POST"
            or parts[:3] != ["api", "v1", "projects"]
            or len(parts) < 5
            or parts[4] in {"traces", "evaluations", "failures", "observability", "media"}
            or parts[4] in PRIVATE_PREFIXES
        ):
            await self.app(scope, receive, send)
            return
        try:
            project = UUID(parts[3])
            state = scope["app"].state
            writer = state.trace_writer
            episode = Episode(project, state.settings.trace_tariffs)
        except Exception:
            await self.app(scope, receive, send)
            return
        status = None

        async def capture(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                if status not in {401, 403, 404, 422} and (
                    len(episode.spans) > 1 or episode.events
                ):
                    message.setdefault("headers", []).append(
                        (b"x-buildlens-trace-id", episode.id.hex.encode())
                    )
            await send(message)

        try:
            with episode.activate(), span("http.request"):
                await self.app(scope, receive, capture)
        finally:
            if status not in {401, 403, 404, 422}:
                with suppress(Exception):
                    data = episode.finish(status)
                    if len(data["spans"]) > 1 or data["events"]:
                        writer.submit(project, data)
