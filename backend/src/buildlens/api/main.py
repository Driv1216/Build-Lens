from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from starlette.middleware.trustedhost import TrustedHostMiddleware

from buildlens import __version__
from buildlens.api.ask_routes import router as ask_router
from buildlens.api.ask_routes import runtime_router as ask_runtime_router
from buildlens.api.context_routes import router as context_router
from buildlens.api.context_routes import runtime_router as context_runtime_router
from buildlens.api.processing_routes import router as processing_router
from buildlens.api.retrieval_routes import router as embedding_router
from buildlens.api.routes import router as projects_router
from buildlens.api.schemas import HealthResponse
from buildlens.api.semantic_generation_routes import router as generation_router
from buildlens.api.semantic_generation_routes import runtime_router as generation_runtime_router
from buildlens.api.semantic_routes import router as semantic_router
from buildlens.api.snapshot_routes import router as snapshots_router
from buildlens.api.structural_routes import router as structural_router
from buildlens.core.config import Settings, get_settings
from buildlens.infrastructure.runtime import LocalRuntime


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create the HTTP adapter without making startup depend on database availability."""
    active_settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        runtime = LocalRuntime(active_settings)
        for name, value in vars(runtime).items():
            setattr(app.state, name, value)
        try:
            yield
        finally:
            await runtime.close()

    app = FastAPI(title="BuildLens API", version=__version__, lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type"],
    )
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["localhost", "127.0.0.1", "testserver"],
    )

    from buildlens.api.trace_capture import PRIVATE_PREFIXES

    def external_private(path: str) -> bool:
        parts = path.strip("/").split("/")
        return path.startswith("/api/v1/integrations/") or (
            parts[:3] == ["api", "v1", "projects"] and len(parts) > 4
            and parts[4] in PRIVATE_PREFIXES
        )

    @app.middleware("http")
    async def local_mutation_guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            origin = request.headers.get("origin")
            allowed = {"http://localhost:5173", "http://127.0.0.1:5173"}
            if origin and origin not in allowed:
                rejected = JSONResponse(
                    status_code=403,
                    content={
                        "detail": {
                            "code": "ORIGIN_NOT_ALLOWED",
                            "message": "Mutation origin is not allowed.",
                        }
                    },
                )
                if request.url.path.rstrip("/").endswith("/ask") or external_private(
                    request.url.path
                ):
                    rejected.headers["Cache-Control"] = "no-store"
                return rejected
            if (
                request.url.path.rstrip("/").endswith(
                    (
                        "/snapshots",
                        "/structure",
                        "/processing",
                        "/semantic/catalog",
                        "/architecture",
                        "/architecture-rules",
                        "/flow/evidence",
                        "/flow",
                        "/flow/traces",
                        "/impact/preparations",
                        "/impact/proposals/interpret",
                        "/impact/analyses",
                        "/flow/explanations/plan",
                        "/flow/explanations",
                        "/semantic/generation/plan",
                        "/semantic/generation",
                        "/embeddings",
                        "/semantic-search",
                        "/search",
                        "/context",
                        "/ask",
                        "/lab/experiments",
                        "/lab/validate",
                        "/lab/indexes",
                        "/lab/probe",
                        "/lab/loader-diff",
                    )
                )
                or "/media" in request.url.path
                or "/observability" in request.url.path
                or "/knowledge" in request.url.path
                or "/plans" in request.url.path
                or "/builds" in request.url.path
                or "/build-sessions" in request.url.path
                or "/runtime/workflows" in request.url.path
                or "/investigations" in request.url.path.split("/api/v1/projects/")[-1]
                or request.url.path.rstrip("/").endswith("/tools/invoke")
                or external_private(request.url.path)
            ) and request.headers.get("content-type", "").split(";", 1)[
                0
            ].strip().lower() != "application/json":
                rejected = JSONResponse(
                    status_code=415,
                    content={
                        "detail": {
                            "code": "JSON_REQUIRED",
                            "message": "Mutation requires JSON.",
                        }
                    },
                )
                if request.url.path.rstrip("/").endswith("/ask") or external_private(
                    request.url.path
                ):
                    rejected.headers["Cache-Control"] = "no-store"
                return rejected
        result = await call_next(request)
        if (
            request.url.path.rstrip("/").endswith("/ask")
            or "/media" in request.url.path
            or "/observability" in request.url.path
            or "/knowledge" in request.url.path
            or "/plans" in request.url.path
            or "/builds" in request.url.path
            or "/build-sessions" in request.url.path
            or "/runtime/workflows" in request.url.path
            or "/investigations" in request.url.path
            or "/tools" in request.url.path
            or external_private(request.url.path)
        ):
            result.headers["Cache-Control"] = "no-store"
        return result

    @app.get("/api/v1/health", response_model=HealthResponse, tags=["health"])
    def health() -> HealthResponse:
        return HealthResponse(status="ok", environment=active_settings.environment)

    from buildlens.api.errors import register_errors

    register_errors(app)

    from buildlens.api.observability_routes import router as observability_router
    from buildlens.api.trace_capture import Capture

    if active_settings.observability_enabled:
        app.add_middleware(Capture)
    from buildlens.api.media_routes import router as media_router

    app.include_router(media_router)
    app.include_router(observability_router)
    app.include_router(projects_router)
    app.include_router(snapshots_router)
    app.include_router(structural_router)
    app.include_router(processing_router)
    app.include_router(semantic_router)
    from buildlens.api.architecture_routes import router as architecture_router

    app.include_router(architecture_router)
    from buildlens.api.architecture_rule_routes import router as architecture_rule_router

    app.include_router(architecture_rule_router)
    from buildlens.api.flow_routes import router as flow_router

    app.include_router(flow_router)
    from buildlens.api.impact_routes import router as impact_router

    app.include_router(impact_router)
    from buildlens.api.investigation_routes import router as investigation_router
    from buildlens.api.planning_routes import plans as plan_router
    from buildlens.api.planning_routes import tools as tools_router

    app.include_router(investigation_router)
    from buildlens.api.knowledge_routes import router as knowledge_router

    app.include_router(knowledge_router)
    app.include_router(plan_router)
    app.include_router(tools_router)
    from buildlens.api.build_routes import router as build_router

    app.include_router(build_router)
    from buildlens.api.build_completion_routes import router as build_completion_router

    app.include_router(build_completion_router)
    from buildlens.api.build_sessions import router as build_session_router

    app.include_router(build_session_router)
    from buildlens.api.external_routes import callbacks as external_callbacks
    from buildlens.api.external_routes import router as external_router

    app.include_router(external_router)
    app.include_router(external_callbacks)
    from buildlens.api.skills_routes import router as skills_router

    app.include_router(skills_router)
    from buildlens.api.reviews_routes import router as reviews_router

    app.include_router(reviews_router)
    from buildlens.api.runtime_routes import router as workflow_router

    app.include_router(workflow_router)
    app.include_router(generation_router)
    app.include_router(generation_runtime_router)
    app.include_router(embedding_router)
    app.include_router(context_router)
    app.include_router(context_runtime_router)
    app.include_router(ask_router)
    app.include_router(ask_runtime_router)
    from buildlens.api.lab_routes import router as lab_router
    from buildlens.api.lab_routes import runtime_router as lab_runtime_router

    app.include_router(lab_router)
    app.include_router(lab_runtime_router)
    return app


app = create_app()
