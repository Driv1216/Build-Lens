"""Submit, follow and control background jobs, and run the worker that executes them.

These commands use the database directly, so they work whether or not the API is running.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from uuid import UUID, uuid4

import typer
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError

from buildlens.application.job_handlers import native_registry
from buildlens.application.jobs import (
    JobConflictError,
    JobFailure,
    JobLimitError,
    JobNotFoundError,
    JobsDisabledError,
    JobService,
)
from buildlens.application.pipeline import (
    PipelineBlockedError,
    PipelinePlanChangedError,
    SnapshotRequiredError,
)
from buildlens.application.projects import ProjectNotFoundError
from buildlens.cli.onboard import SnapshotMode, show_plan
from buildlens.core.config import Settings, get_settings
from buildlens.domain.jobs import TERMINAL, Job, JobRequest, JobState
from buildlens.infrastructure.database_admin import schema_state
from buildlens.infrastructure.jobs_worker import Worker, WorkerLimits
from buildlens.infrastructure.persistence.jobs import (
    PublicationGuard,
    SqlAlchemyJobStore,
    guarded_session_factory,
)
from buildlens.infrastructure.runtime import (
    LocalRuntime,
    NativeServices,
    job_service,
    pipeline_service,
)

app = typer.Typer(help="Submit, follow and control background jobs.")


@contextmanager
def _runtime() -> Iterator[LocalRuntime]:
    runtime = LocalRuntime(get_settings())
    try:
        yield runtime
    except JobConflictError as error:
        _fail(error.code, str(error))
    except JobFailure as error:
        _fail(error.code, "The job was refused.")
    except JobsDisabledError as error:
        _fail("JOBS_DISABLED", str(error))
    except JobLimitError as error:
        _fail("JOB_LIMIT_REACHED", str(error))
    except (JobNotFoundError, ProjectNotFoundError) as error:
        _fail("NOT_FOUND", str(error))
    except (PipelinePlanChangedError, PipelineBlockedError, SnapshotRequiredError) as error:
        _fail("PIPELINE_REFUSED", str(error))
    except SQLAlchemyError as error:
        _fail("DATABASE_UNAVAILABLE", type(error).__name__ + "; see `buildlens db status`")
    finally:
        asyncio.run(runtime.close())


def _fail(code: str, message: str) -> None:
    typer.echo(f"{code}: {message}", err=True)
    raise typer.Exit(code=1) from None


def _emit(job: Job) -> None:
    typer.echo(job.model_dump_json(indent=2))


def _line(job: Job) -> str:
    state = "cancelling" if job.cancel_requested and job.state == "running" else job.state
    note = job.error_code or job.waiting_reason or (job.result.outcome if job.result else "")
    return f"{job.id}  {job.kind:<20}{state:<20}attempt {job.attempt}/{job.max_attempts}  {note}"


@app.command()
def submit(project: UUID, request: Path) -> None:
    """Submit one JobRequest JSON file; submitting it again returns the same job."""
    try:
        body = JobRequest.model_validate_json(request.read_bytes())
    except (OSError, ValidationError) as error:
        raise typer.BadParameter(f"Not a valid job request: {type(error).__name__}") from None
    with _runtime() as runtime:
        _emit(job_service(runtime).submit(project, body))


@app.command()
def pipeline(
    project: UUID,
    snapshot: SnapshotMode = SnapshotMode.auto,
    embeddings: bool = typer.Option(False, "--embeddings"),
    yes: bool = typer.Option(False, "--yes", help="Queue the plan without asking."),
) -> None:
    """Show the pipeline plan, ask, then queue exactly that plan for a worker."""
    with _runtime() as runtime:
        service, jobs = pipeline_service(runtime), job_service(runtime)
        plan, seen = service.plan(project, snapshot.value, include_embeddings=embeddings)
        show_plan(plan, seen)
        if not plan.to_run:
            typer.echo("nothing to do: everything is current")
            return
        if not yes:
            typer.confirm(f"Queue {len(plan.to_run)} job(s)?", abort=True)
        confirmed = service.confirm(
            project, plan.digest, plan.snapshot_choice, include_embeddings=embeddings
        )
        for job in jobs.submit_pipeline(confirmed, jobs.pipeline_group(uuid4(), plan.digest)):
            typer.echo(_line(job))


@app.command("list")
def list_jobs(project: UUID, state: str | None = None, limit: int = 50) -> None:
    """Newest jobs first."""
    if state is not None and state not in {*TERMINAL, "blocked", "ready", "running"}:
        raise typer.BadParameter("Unknown job state.")
    selected: JobState | None = state
    with _runtime() as runtime:
        page = job_service(runtime).store.page(
            project,
            state=selected,
            kind=None,
            group=None,
            cursor=None,
            limit=max(1, min(limit, 100)),
        )
        for job in page.items:
            typer.echo(_line(job))


@app.command()
def show(project: UUID, job: UUID) -> None:
    with _runtime() as runtime:
        _emit(job_service(runtime).store.get(project, job))


@app.command()
def watch(project: UUID, job: UUID) -> None:
    """Follow a job until it finishes. Exits 1 unless it succeeded."""
    with _runtime() as runtime:
        jobs = job_service(runtime)
        position, last = 0, ""
        while True:
            seen = jobs.store.get(project, job)
            for event in jobs.store.events(project, job, position, 200):
                position = event.sequence
                detail = " ".join(f"{k}={v}" for k, v in event.detail.items() if v is not None)
                typer.echo(f"{event.at:%H:%M:%S} {event.kind} {detail}")
            if (line := _line(seen)) != last:
                typer.echo(last := line)
            if seen.state in TERMINAL:
                raise typer.Exit(code=0 if seen.state == "succeeded" else 1)
            time.sleep(1)


@app.command()
def cancel(project: UUID, job: UUID) -> None:
    """A queued job stops now; a running one stops at its next database commit."""
    with _runtime() as runtime:
        _emit(job_service(runtime).cancel(project, job, uuid4()))


@app.command()
def retry(project: UUID, job: UUID) -> None:
    """Give a dead job exactly one more attempt. Jobs that depended on it are not revived."""
    with _runtime() as runtime:
        jobs: JobService = job_service(runtime)
        _emit(jobs.retry(project, job, uuid4(), jobs.store.get(project, job).fingerprint))


@app.command()
def workers() -> None:
    """Live workers and the load of each job class."""
    with _runtime() as runtime:
        report = job_service(runtime).store.workers()
        typer.echo(json.dumps(report.model_dump(mode="json"), indent=2))


def build_worker(settings: Settings, runtime: LocalRuntime, classes: str | None) -> Worker:
    registry = native_registry()
    can_verify = bool(
        settings.build_enabled and settings.build_workspace_root and settings.build_runtime_root
    )
    if classes:
        names = frozenset(item.strip() for item in classes.split(","))
        if "vm" in names and not can_verify:
            raise ValueError("The vm class needs Build enabled with its workspace and runtime.")
    else:
        names = registry.classes if can_verify else registry.classes - {"vm"}
    # Leases must not wait for a connection the running jobs hold, so the queue has its own pool.
    engine = create_engine(
        settings.database_url,
        pool_pre_ping=True,
        hide_parameters=True,
        pool_size=8,
        max_overflow=8,
        connect_args={"connect_timeout": 5},
    )

    def services(guard: PublicationGuard) -> NativeServices:
        return NativeServices(runtime, guarded_session_factory(runtime.engine, guard))

    return Worker(
        SqlAlchemyJobStore(engine),
        registry,
        services,
        names,  # type: ignore[arg-type]
        WorkerLimits(
            lease_seconds=settings.job_lease_seconds,
            heartbeat_seconds=settings.job_heartbeat_seconds,
            poll_seconds=settings.job_poll_seconds,
            drain_seconds=settings.job_drain_seconds,
            structural_capacity=settings.job_structural_capacity,
        ),
    )


def worker(
    classes: str | None = typer.Option(
        None,
        help="Comma-separated: structural, database, local_ml, vm. "
        "Default: all, with vm only when Build is configured.",
    ),
    once: bool = typer.Option(False, "--once", help="Finish the work that can run now and exit."),
) -> None:
    """Run queued jobs until stopped. The first SIGTERM or Ctrl-C drains; the second exits now."""
    settings = get_settings()
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("buildlens").setLevel(logging.INFO)
    if not settings.jobs_enabled:
        _fail("JOBS_DISABLED", "Set BUILDLENS_JOBS_ENABLED=true to run background jobs.")
    schema = schema_state(settings)
    if schema.state != "current":
        _fail("SCHEMA_MISMATCH", f"database schema is {schema.message}")
    stop = Event()

    def request_stop(*_: object) -> None:
        if stop.is_set():
            os._exit(130)
        stop.set()

    runtime = LocalRuntime(settings)
    try:
        try:
            service = build_worker(settings, runtime, classes)
        except ValueError as error:
            raise typer.BadParameter(str(error)) from None
        for name in (signal.SIGTERM, signal.SIGINT):
            signal.signal(name, request_stop)
        summary = service.run(stop, once=once)
    finally:
        asyncio.run(runtime.close())
    typer.echo(
        f"succeeded {summary.succeeded}, failed {summary.failed}, "
        f"rescheduled {summary.rescheduled}, cancelled {summary.cancelled}, "
        f"lost {summary.lost}, abandoned {summary.abandoned}"
    )
    if summary.abandoned:
        raise typer.Exit(code=1)
