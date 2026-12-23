from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from buildlens import __version__
from buildlens.api.errors import register_errors
from buildlens.api.http_policy import ALLOWED_HOSTS, ALLOWED_ORIGINS, enforce
from buildlens.api.registry import routers
from buildlens.api.schemas import HealthResponse
from buildlens.api.trace_capture import Capture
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
        allow_origins=list(ALLOWED_ORIGINS),
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type"],
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(ALLOWED_HOSTS))
    app.middleware("http")(enforce)

    @app.get("/api/v1/health", response_model=HealthResponse, tags=["health"])
    def health() -> HealthResponse:
        return HealthResponse(status="ok", environment=active_settings.environment)

    register_errors(app)
    if active_settings.observability_enabled:
        app.add_middleware(Capture)
    for router in routers():
        app.include_router(router)
    return app


app = create_app()
