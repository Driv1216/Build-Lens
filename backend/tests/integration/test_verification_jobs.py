"""Verification batches as background jobs, on PostgreSQL with a scripted runner."""

from __future__ import annotations

from pathlib import Path
from threading import Event
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from buildlens.api.main import create_app
from buildlens.application.build_verification import VerificationEngine
from buildlens.application.builds import BuildService
from buildlens.application.job_handlers import native_registry
from buildlens.application.jobs import JobConflictError, JobsDisabledError, JobService
from buildlens.application.verification_jobs import submit_batch
from buildlens.core.config import Settings
from buildlens.domain.jobs import JobRequest
from buildlens.infrastructure.jobs_worker import Worker, WorkerLimits, WorkerSummary
from buildlens.infrastructure.persistence.build_verification import SqlAlchemyVerifications
from buildlens.infrastructure.persistence.builds import SqlAlchemyBuilds
from buildlens.infrastructure.persistence.jobs import (
    PublicationGuard,
    SqlAlchemyJobStore,
    guarded_session_factory,
)
from tests.build_support import Stack, build_stack

pytestmark = pytest.mark.integration


def jobs_for(engine: Engine, *, enabled: bool = True) -> JobService:
    return JobService(
        SqlAlchemyJobStore(engine), native_registry(), enabled=enabled, max_pending=200
    )


def drain(engine: Engine, stack: Stack) -> WorkerSummary:
    """The real worker and handlers over guarded sessions; only the VM runner is scripted."""

    def services(guard: PublicationGuard) -> SimpleNamespace:
        sessions = guarded_session_factory(engine, guard)

        def verification(project: UUID) -> VerificationEngine:
            builds = BuildService(SqlAlchemyBuilds(sessions), stack.builds.checkpoints)
            return VerificationEngine(
                builds,
                SqlAlchemyVerifications(sessions),
                stack.runner,
                stack.engine.authenticate,
                stack.engine.impact_closed,
            )

        return SimpleNamespace(verification=verification)

    limits = WorkerLimits(heartbeat_seconds=0.1, poll_seconds=0.02)
    worker = Worker(
        SqlAlchemyJobStore(engine), native_registry(), services, frozenset({"vm"}), limits
    )
    return worker.run(Event(), once=True)


def test_a_batch_is_queued_with_its_reservation_and_settled_by_the_worker(
    pg_engine: Engine, tmp_path: Path
) -> None:
    stack, jobs = build_stack(pg_engine, tmp_path), jobs_for(pg_engine)
    build = stack.ready()
    state, request = stack.approved(build, count=3), uuid4()
    arguments = (stack.project, state.run, state.id, state.generation, request)
    with pytest.raises(JobsDisabledError):
        submit_batch(stack.engine, jobs_for(pg_engine, enabled=False), *arguments)
    assert stack.store.get(stack.project, state.run) == build

    pending, queued = submit_batch(stack.engine, jobs, *arguments)
    assert submit_batch(stack.engine, jobs, *arguments) == (pending, queued)
    assert [job.kind for job in queued] == ["verification.shard"] * 3 + ["verification.combine"]
    assert queued[-1].state == "blocked" and queued[-1].dependency_policy == "settled"
    with pytest.raises(JobConflictError) as refused:
        jobs.submit(stack.project, JobRequest(request=uuid4(), payload=queued[0].payload))
    assert refused.value.code == "JOB_KIND_NOT_SUBMITTABLE"

    assert drain(pg_engine, stack).succeeded == 4
    final = stack.journal.get(stack.project, state.run, state.id)
    assert final.status == "complete" and stack.runner.calls == 3
    assert final.report is not None and final.report.status == "verified"
    assert jobs.store.get(stack.project, queued[-1].id).result.run_outcome == "verified"  # type: ignore[union-attr]


def test_a_failed_or_cancelled_shard_stays_missing_and_the_batch_still_settles(
    pg_engine: Engine, tmp_path: Path
) -> None:
    stack, jobs = build_stack(pg_engine, tmp_path), jobs_for(pg_engine)
    state = stack.approved(stack.ready(), count=2)
    _, queued = submit_batch(
        stack.engine, jobs, stack.project, state.run, state.id, state.generation, uuid4()
    )

    def cancel_first() -> None:
        if stack.runner.calls == 1:
            jobs.cancel(stack.project, queued[0].id, uuid4())

    stack.runner.before_return = cancel_first
    summary = drain(pg_engine, stack)
    assert (summary.succeeded, summary.cancelled) == (2, 1)
    final = stack.journal.get(stack.project, state.run, state.id)
    assert final.status == "complete" and len(final.receipts) == 1
    assert final.report is not None and final.report.status == "unverified"
    assert queued[0].id in stack.runner.fenced

    second = stack.approved(stack.store.get(stack.project, state.run), count=1)
    _, queued = submit_batch(
        stack.engine, jobs, stack.project, state.run, second.id, second.generation, uuid4()
    )
    stack.runner.fail = True
    assert drain(pg_engine, stack).failed == 1
    shard = jobs.store.get(stack.project, queued[0].id)
    assert (shard.state, shard.error_code) == ("dead", "SCRIPTED_RUNNER_INTERRUPTION")
    assert stack.journal.get(stack.project, state.run, second.id).status == "complete"


def test_the_batch_route_needs_the_build_operator(pg_engine: Engine) -> None:
    path = f"/api/v1/projects/{uuid4()}/builds/{uuid4()}/verification/{uuid4()}/batch"
    body = {"generation": 0, "request": str(uuid4())}
    url = pg_engine.url.render_as_string(hide_password=False)
    with TestClient(create_app(Settings(database_url=url, jobs_enabled=True))) as client:
        refused = client.post(path, json=body)
    assert (refused.status_code, refused.json()["detail"]["code"]) == (503, "BUILD_DISABLED")
