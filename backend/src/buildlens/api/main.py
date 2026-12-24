from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from threading import Thread
from typing import cast

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.datastructures import State
from starlette.middleware.trustedhost import TrustedHostMiddleware

from buildlens import __version__
from buildlens.api.errors import register_errors
from buildlens.api.http_policy import ALLOWED_HOSTS, ALLOWED_ORIGINS, enforce
from buildlens.api.incidents import Incidents
from buildlens.api.registry import routers
from buildlens.api.schemas import HealthResponse
from buildlens.api.trace_capture import Capture
from buildlens.core.config import Settings, get_settings
from buildlens.infrastructure.database_admin import warn_on_schema_mismatch
from buildlens.infrastructure.runtime import LocalRuntime


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create the HTTP adapter without making startup depend on database availability."""
    active_settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # One object, never copies: workers created lazily through ``app.state`` belong to the
        # runtime, so ``close`` sees them.
        runtime = LocalRuntime(active_settings)
        app.state = cast(State, runtime)
        Thread(target=warn_on_schema_mismatch, args=(active_settings,), daemon=True).start()
        try:
            yield
        finally:
            await runtime.close()

    app = FastAPI(title="BuildLens API", version=__version__, lifespan=lifespan)
    # Middleware added later wraps the earlier ones. The error layer goes in first, so its
    # responses still get CORS and no-store headers.
    register_errors(app)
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

    if active_settings.observability_enabled:
        app.add_middleware(Capture)
    app.add_middleware(Incidents)
    for router in routers():
        app.include_router(router)
    return app


app = create_app()
