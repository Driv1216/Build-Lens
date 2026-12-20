"""Typer surface for the same typed planning and native tool applications."""

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from time import monotonic
from typing import Any
from uuid import UUID, uuid4

import typer
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from buildlens.application.tools import Scope, ToolError, Work
from buildlens.core.config import get_settings
from buildlens.domain.planning import Draft, Intent
from buildlens.infrastructure.planning_runtime import PlanningRuntime, planning_runtime
from buildlens.infrastructure.runtime import LocalRuntime

app = typer.Typer(help="Prepare, revise, and inspect snapshot-bound engineering plans.")
tools = typer.Typer(help="Discover and invoke native repository tools.")


def _run(call: Callable[[PlanningRuntime], Any], *, emit: bool = True) -> None:
    runtime = LocalRuntime(get_settings())
    try:
        value = call(planning_runtime(runtime))
        if hasattr(value, "__await__"):
            value = asyncio.run(value)
        if emit:
            typer.echo(json.dumps(value, ensure_ascii=True, sort_keys=True, indent=2))
    except ToolError as error:
        typer.echo(json.dumps({"code": error.code, "outcome": error.outcome}), err=True)
        raise typer.Exit(1) from None
    except SQLAlchemyError:
        typer.echo('{"code":"PLAN_DATABASE_UNAVAILABLE"}', err=True)
        raise typer.Exit(1) from None
    except (ValidationError, ValueError, OSError):
        typer.echo('{"code":"INVALID_PLANNING_REQUEST"}', err=True)
        raise typer.Exit(2) from None
    finally:
        asyncio.run(runtime.close())


def _input(path: Path) -> bytes:
    with path.open("rb") as stream:
        data = stream.read(262_145)
    if len(data) > 262_144:
        raise ValueError("Request byte limit")
    return data


@app.command()
def create(project: UUID, request: Path, request_id: UUID | None = None) -> None:
    _run(
        lambda runtime: runtime.planning.create(
            project,
            Intent.model_validate_json(_input(request)),
            request_id or uuid4(),
        )
    )


@app.command()
def revise(
    project: UUID, plan: UUID, parent: UUID, request: Path, request_id: UUID | None = None
) -> None:
    _run(
        lambda runtime: runtime.planning.revise(
            project,
            plan,
            Intent.model_validate_json(_input(request)),
            parent,
            request_id or uuid4(),
        )
    )


@app.command()
def prepare(project: UUID, plan: UUID) -> None:
    _run(lambda runtime: runtime.planning.prepare(project, plan))


@app.command()
def draft(project: UUID, plan: UUID, request: Path) -> None:
    _run(
        lambda runtime: runtime.planning.submit_draft(
            project,
            plan,
            Draft.model_validate_json(_input(request)),
        )
    )


@app.command()
def preview(project: UUID, plan: UUID) -> None:
    _run(lambda runtime: runtime.planning.preview(project, plan))


@app.command()
def generate(project: UUID, plan: UUID, digest: str) -> None:
    _run(lambda runtime: runtime.planning.generate(project, plan, digest))


@app.command()
def confirm_candidate(
    project: UUID, plan: UUID, candidate: UUID, digest: str, prepare: bool = False
) -> None:
    _run(
        lambda runtime: runtime.planning.confirm_candidate(
            project,
            plan,
            candidate,
            digest,
            prepare,
        )
    )


@app.command()
def publish(project: UUID, plan: UUID, request_id: UUID | None = None) -> None:
    _run(lambda runtime: runtime.planning.publish(project, plan, request_id))


@app.command()
def cancel(project: UUID, plan: UUID) -> None:
    _run(lambda runtime: runtime.planning.cancel(project, plan))


@app.command()
def show(project: UUID, plan: UUID, revision: UUID | None = None) -> None:
    _run(
        lambda runtime: (
            runtime.planning.read_revision(project, plan, revision)
            if revision
            else runtime.planning.get(project, plan)
        )
    )


@app.command()
def history(project: UUID, plan: UUID | None = None, limit: int = 30, offset: int = 0) -> None:
    _run(
        lambda runtime: (
            runtime.store.revisions(project, plan, min(max(limit, 1), 100), offset)
            if plan
            else runtime.store.list_plans(project, min(max(limit, 1), 100), offset)
        )
    )


@app.command()
def review(
    project: UUID,
    plan: UUID,
    revision: UUID,
    strategy: str,
    api: str = "http://127.0.0.1:8000/api/v1",
) -> None:
    from buildlens.cli.build import call_endpoint, output

    output(
        call_endpoint(
            api,
            f"/projects/{project}/plans/{plan}/revisions/{revision}/review",
            dict(strategy=strategy),
        )
    )


@app.command()
def approve(
    project: UUID,
    plan: UUID,
    revision: UUID,
    strategy: str,
    review: str,
    exceptions: Path | None = None,
    api: str = "http://127.0.0.1:8000/api/v1",
) -> None:
    from buildlens.cli.build import call_endpoint, output, read_request

    decision = dict(review=review, exceptions=read_request(exceptions) if exceptions else {})
    output(
        call_endpoint(
            api,
            f"/projects/{project}/plans/{plan}/revisions/{revision}/approve",
            dict(strategy=strategy, decision=decision),
        )
    )


@tools.command("list")
def list_tools(project: UUID, snapshot: UUID) -> None:
    _run(
        lambda runtime: [
            item.model_dump(mode="json")
            for item in runtime.dispatcher.discover(Scope(project, snapshot, "cli"))
        ]
    )


@tools.command()
def invoke(project: UUID, snapshot: UUID, name: str, request: Path, version: int = 1) -> None:
    def call(runtime: PlanningRuntime) -> Any:
        value = json.loads(_input(request))
        if not isinstance(value, dict):
            raise ToolError("INVALID_TOOL_ARGUMENTS", "invalid")
        result = runtime.dispatcher.invoke(
            Scope(project, snapshot, "cli"),
            name,
            value,
            Work(monotonic() + 20),
            version,
        )
        if result.receipt.outcome != "completed":
            typer.echo(result.model_dump_json(), err=True)
            raise typer.Exit(1)
        return result.model_dump(mode="json")

    _run(call)


@tools.command()
def receipt(project: UUID, snapshot: UUID, invocation: UUID) -> None:
    _run(
        lambda runtime: runtime.inventory.receipt(
            Scope(project, snapshot, "cli"),
            invocation,
        ).model_dump(mode="json")
    )


@app.command()
def verify(project: UUID, plan: UUID, revision: UUID) -> None:
    _run(lambda runtime: runtime.planning.verify_revision(project, plan, revision))


@app.command()
def export(project: UUID, plan: UUID, revision: UUID) -> None:
    def call(runtime: PlanningRuntime) -> None:
        typer.echo(runtime.store.canonical_revision(project, plan, revision), nl=False)

    _run(call, emit=False)
