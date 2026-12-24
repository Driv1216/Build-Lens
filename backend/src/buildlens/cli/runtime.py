"""Operator controls for application-owned production workflows."""

import asyncio
from enum import StrEnum
from pathlib import Path
from uuid import UUID

import typer
from sqlalchemy.engine import make_url

from buildlens.cli.build import call_endpoint, read_request
from buildlens.cli.investigate import output
from buildlens.core.config import get_settings

app = typer.Typer(help="Inspect, advance and recover production LangGraph workflows.")


class Action(StrEnum):
    advance = "advance"
    resume = "resume"
    cancel = "cancel"
    recover = "recover"
    decisions = "decisions"


@app.command()
def create(project: UUID, payload: Path, api: str = "http://127.0.0.1:8000/api/v1") -> None:
    output(call_endpoint(api, f"/projects/{project}/runtime/workflows", read_request(payload)))


@app.command()
def inspect(
    project: UUID, run: UUID | None = None, api: str = "http://127.0.0.1:8000/api/v1"
) -> None:
    path = f"/projects/{project}/runtime/workflows" + (f"/{run}" if run else "")
    output(call_endpoint(api, path))


@app.command()
def control(
    project: UUID,
    run: UUID,
    action: Action,
    payload: Path,
    api: str = "http://127.0.0.1:8000/api/v1",
) -> None:
    output(
        call_endpoint(
            api,
            f"/projects/{project}/runtime/workflows/{run}/{action.value}",
            read_request(payload),
            get_settings().runtime_invocation_seconds + 30,
        )
    )


@app.command()
def evidence(
    project: UUID, run: UUID, reference: str, api: str = "http://127.0.0.1:8000/api/v1"
) -> None:
    if not reference or any(
        c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.:"
        for c in reference
    ):
        raise typer.BadParameter("Use an exact retained evidence ID")
    output(call_endpoint(api, f"/projects/{project}/runtime/workflows/{run}/evidence/{reference}"))


@app.command()
def events(
    project: UUID, run: UUID, after: int = 0, api: str = "http://127.0.0.1:8000/api/v1"
) -> None:
    output(call_endpoint(api, f"/projects/{project}/runtime/workflows/{run}/events?after={after}"))


@app.command()
def maintenance(
    project: UUID, payload: Path | None = None, api: str = "http://127.0.0.1:8000/api/v1"
) -> None:
    """Report bytes; an explicit mutation payload collects eligible terminal threads."""
    output(
        call_endpoint(
            api,
            f"/projects/{project}/runtime/workflows/maintenance/usage",
            read_request(payload) if payload else None,
        )
    )


@app.command("setup-checkpoints")
def setup_checkpoints(runtime_role: str) -> None:
    """Explicit operator upgrade, using native database owner credentials."""
    from buildlens.infrastructure.runtime_checkpoints import setup

    dsn = make_url(get_settings().database_url).set(drivername="postgresql")
    asyncio.run(setup(dsn.render_as_string(hide_password=False), runtime_role))
    output({"schema": "buildlens_graph", "version": 1, "runtime_role": runtime_role})
