"""One command from a repository path to every current model, with the plan shown first."""

from __future__ import annotations

import asyncio
import json
import os
import time
from enum import StrEnum
from pathlib import Path
from uuid import UUID

import typer
from sqlalchemy.exc import SQLAlchemyError

from buildlens.api.job_schemas import plan_response
from buildlens.application.pipeline import (
    PipelineBlockedError,
    PipelinePlanChangedError,
    PipelineService,
    SnapshotRequiredError,
    classify,
)
from buildlens.application.projects import CreateProjectCommand, ProjectService
from buildlens.application.snapshots import RepositoryComparison
from buildlens.core.config import get_settings
from buildlens.domain.pipeline import PipelinePlan, StageName
from buildlens.infrastructure.persistence.repositories import SqlAlchemyProjectRepository
from buildlens.infrastructure.runtime import LocalRuntime, pipeline_service


class SnapshotMode(StrEnum):
    auto = "auto"
    new = "new"
    keep = "keep"


def show_plan(plan: PipelinePlan, seen: RepositoryComparison | None) -> None:
    if seen is not None:
        typer.echo(
            "repository: unchanged since the latest snapshot"
            if seen.unchanged
            else f"repository: {', '.join(seen.reasons)} "
            f"({seen.added} added, {seen.changed} changed, {seen.removed} removed)"
        )
        if seen.uncompared:
            typer.echo(f"  {seen.uncompared} unreadable file(s) could not be compared")
    for stage in plan.stages:
        why = f" ({', '.join(stage.reasons)})" if stage.reasons else ""
        typer.echo(f"  {stage.action:<8}{stage.name:<15}{stage.observation.state}{why}")


def _project(runtime: LocalRuntime, root: Path, name: str | None, create: bool) -> UUID | None:
    """The project registered for this directory, whatever spelling of its path was stored."""
    with runtime.session_factory() as session:
        service = ProjectService(SqlAlchemyProjectRepository(session))
        for item in service.list():
            if os.path.realpath(os.path.expanduser(item.root_path)) == str(root):
                return item.id
        if not create:
            return None
        return service.create(CreateProjectCommand(name or root.name or "repository", str(root))).id


def _fail(code: str, message: str) -> None:
    typer.echo(f"{code}: {message}", err=True)
    raise typer.Exit(code=1)


def _run(service: PipelineService, plan: PipelinePlan, as_json: bool) -> None:
    started = time.monotonic()
    current: list[StageName] = []

    def report(stage: StageName, step: str) -> None:
        if step == "running":
            current.append(stage)
            typer.echo(f"[{time.monotonic() - started:7.1f}s] {stage}: running", err=as_json)

    try:
        results = service.execute(plan, report)
    except SQLAlchemyError:
        _fail("DATABASE_UNAVAILABLE", "The database failed. Run the command again to resume.")
    except Exception as error:
        verdict = classify(error)
        if verdict is None:
            raise
        where = current[-1] if current else "start"
        _fail(verdict.code, f"stopped at {where}. Finished stages are kept; run again to resume.")
    if as_json:
        typer.echo(json.dumps({k: v.model_dump(mode="json") for k, v in results.items()}, indent=2))
        return
    for stage, result in results.items():
        gaps = ", ".join(f"{key}: {value}" for key, value in result.gaps.items())
        typer.echo(
            f"  {stage:<15}{result.outcome} ({result.run_outcome})"
            + (f"  not covered: {gaps}" if gaps else "")
        )
    typer.echo(f"finished in {time.monotonic() - started:.1f}s")


def onboard(
    path: Path = typer.Argument(..., exists=True, file_okay=False, resolve_path=True),
    plan_only: bool = typer.Option(False, "--plan", help="Show what would run and stop."),
    name: str | None = typer.Option(None, help="Project name when it is registered now."),
    embeddings: bool = typer.Option(
        False, "--embeddings", help="Also prepare local embeddings (needs the downloaded model)."
    ),
    snapshot: SnapshotMode = typer.Option(
        SnapshotMode.auto, help="auto compares the repository with the latest snapshot."
    ),
    yes: bool = typer.Option(False, "--yes", help="Run the plan without asking."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Bring a repository's snapshot, evidence and models up to date, in this process.

    Shows the plan, asks, then runs only that plan. An unchanged repository plans no work. Nothing
    paid or external is ever part of it, and ``--plan`` stores nothing.
    """
    runtime = LocalRuntime(get_settings())
    try:
        project = _project(runtime, path, name, create=not plan_only)
        if project is None:
            typer.echo("This directory is not registered; every stage would run once it is.")
            return
        service = pipeline_service(runtime)
        try:
            plan, seen = service.plan(project, snapshot.value, include_embeddings=embeddings)
        except SnapshotRequiredError as error:
            _fail("SNAPSHOT_REQUIRED", str(error))
        if as_json:
            if plan_only:
                typer.echo(plan_response(plan, seen).model_dump_json(indent=2))
        else:
            typer.echo(f"project: {project}")
            show_plan(plan, seen)
        if plan_only:
            return
        if not plan.executable:
            _fail("PIPELINE_BLOCKED", "A required stage cannot run.")
        if not plan.to_run:
            typer.echo("{}" if as_json else "nothing to do: everything is current")
            return
        if not yes:
            typer.confirm(f"Run {len(plan.to_run)} stage(s)?", abort=True, err=as_json)
        try:
            confirmed = service.confirm(
                project, plan.digest, plan.snapshot_choice, include_embeddings=embeddings
            )
        except (PipelinePlanChangedError, PipelineBlockedError) as error:
            _fail("PIPELINE_PLAN_CHANGED", str(error))
        _run(service, confirmed, as_json)
    except SQLAlchemyError as error:
        _fail("DATABASE_UNAVAILABLE", type(error).__name__ + "; see `buildlens db status`")
    finally:
        asyncio.run(runtime.close())
