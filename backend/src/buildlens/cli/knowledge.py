"""Use the authenticated loopback server, including for review and generation."""

from pathlib import Path
from uuid import UUID

import typer

from buildlens.cli.build import call_endpoint, output, read_request

app = typer.Typer(no_args_is_help=True)
API = "http://127.0.0.1:8000/api/v1"


@app.command()
def runs(project: UUID, offset: int = 0, api: str = API) -> None:
    output(call_endpoint(api, f"/projects/{project}/knowledge/runs?offset={offset}"))


@app.command()
def memory(
    project: UUID, entry: UUID | None = None, request: Path | None = None, api: str = API
) -> None:
    route = f"/projects/{project}/knowledge/memory" + (f"/{entry}" if entry else "")
    output(call_endpoint(api, route, read_request(request) if request else None))


@app.command()
def recurrences(project: UUID, api: str = API) -> None:
    """Show lessons that several recorded runs left behind. They stay provisional."""
    output(call_endpoint(api, f"/projects/{project}/knowledge/memory/recurrences"))


@app.command()
def claims(project: UUID, offset: int = 0, api: str = API) -> None:
    output(call_endpoint(api, f"/projects/{project}/knowledge/claims?offset={offset}"))


@app.command()
def claim(project: UUID, claim: UUID, api: str = API) -> None:
    output(call_endpoint(api, f"/projects/{project}/knowledge/claims/{claim}"))


@app.command()
def submit(project: UUID, operation: str, request: Path, api: str = API) -> None:
    """Submit a typed search, claims, trace, diff or teach request."""
    if operation not in {"search", "claims", "trace", "diff", "teach"}:
        raise typer.BadParameter("Unsupported knowledge operation")
    output(call_endpoint(api, f"/projects/{project}/knowledge/{operation}", read_request(request)))
