"""The real ``buildlens worker`` process: SIGKILL, SIGSTOP, drain and lost connections.

A native publication is held open by a table lock taken from the test, so each signal arrives
while the handler is in the middle of its commit, not merely near it.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from buildlens.api.main import create_app
from buildlens.application.jobs import Heartbeat, JobRegistry
from buildlens.core.config import Settings
from buildlens.domain.jobs import Claim, Job, JobPayload, JobResult, Settlement
from buildlens.infrastructure import jobs_worker
from buildlens.infrastructure.jobs_worker import Worker, WorkerLimits
from buildlens.infrastructure.persistence.jobs import SqlAlchemyJobStore
from tests.flow_support import FLOW_REPOSITORY
from tests.jobs_support import add, project, run_now, spec
from tests.semantic_support import write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.name != "posix", reason="process signals"),
]
BACKEND = Path(__file__).resolve().parents[2]
LEASE = 5.0
# The table each kind publishes into, in the order one worker reaches them.
PUBLISHES = {
    "snapshot.create": "project_versions",
    "structure.analyze": "structural_analyses",
    "content.process": "processing_runs",
    "flow.evidence": "flow_evidence_runs",
    "catalog.build": "semantic_catalog_runs",
    "architecture.build": "architecture_runs",
    "flow.build": "flow_runs",
}


def until(
    check: Callable[[], object], seconds: float = 30, process: subprocess.Popen[bytes] | None = None
) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        assert process is None or process.poll() is None, "the worker exited early"
        assert time.monotonic() < deadline, "condition was not reached"
        time.sleep(0.05)


@contextmanager
def worker(engine: Engine, log: Path, *arguments: str) -> Iterator[subprocess.Popen[bytes]]:
    environment = {
        **os.environ,
        "BUILDLENS_DATABASE_URL": engine.url.render_as_string(hide_password=False),
        "BUILDLENS_JOBS_ENABLED": "true",
        "BUILDLENS_JOB_LEASE_SECONDS": str(LEASE),
        "BUILDLENS_JOB_HEARTBEAT_SECONDS": "0.5",
        "BUILDLENS_JOB_POLL_SECONDS": "0.05",
        "PYTHONPATH": f"{BACKEND / 'src'}:{BACKEND}",
    }
    with log.open("ab") as stream:
        process = subprocess.Popen(
            [sys.executable, "-c", "from buildlens.cli.main import app; app()", "worker",
             *arguments],
            cwd=log.parent,
            env=environment,
            stdout=stream,
            stderr=stream,
            start_new_session=True,
        )  # fmt: skip
    try:
        yield process
    finally:
        if process.poll() is None:
            process.send_signal(signal.SIGCONT)
            process.kill()
        process.wait(10)


@contextmanager
def held(engine: Engine, *tables: str) -> Iterator[Callable[[], set[str]]]:
    """Block inserts into ``tables``; yields the tables some session is waiting to insert into."""
    with engine.connect() as holder:
        for table in tables:
            holder.execute(text(f"LOCK TABLE {table} IN SHARE MODE"))

        def blocked() -> set[str]:
            with engine.connect() as connection:
                return set(
                    connection.scalars(
                        text(
                            "SELECT c.relname FROM pg_locks l JOIN pg_class c ON c.oid=l.relation "
                            "WHERE c.relname=ANY(:tables) AND NOT l.granted"
                        ),
                        {"tables": list(tables)},
                    )
                )

        yield blocked
        holder.rollback()


def rows(engine: Engine, table: str) -> int:
    with engine.connect() as connection:
        return int(connection.scalar(text(f"SELECT count(*) FROM {table}")) or 0)


def queued_pipeline(engine: Engine, root: Path) -> tuple[UUID, dict[str, UUID]]:
    root.mkdir()
    write(root, FLOW_REPOSITORY)
    settings = Settings(
        database_url=engine.url.render_as_string(hide_password=False), jobs_enabled=True
    )
    with TestClient(create_app(settings)) as client:
        body = {"name": "shop", "root_path": str(root)}
        owner = client.post("/api/v1/projects", json=body).json()["id"]
        base = f"/api/v1/projects/{owner}"
        plan = client.post(f"{base}/pipeline/plan", json={}).json()
        jobs = client.post(
            f"{base}/jobs/pipeline",
            json={"request": str(uuid4()), "digest": plan["digest"], "snapshot": "new"},
        ).json()["jobs"]
    return UUID(owner), {job["kind"]: UUID(job["id"]) for job in jobs}


def _failed(store: SqlAlchemyJobStore, owner: UUID, jobs: dict[str, UUID]) -> list[Job]:
    found = [store.get(owner, job) for job in jobs.values()]
    return [job for job in found if job.state in {"dead", "dependency_failed"}]


def test_sigkill_during_every_publication_then_restart_publishes_each_stage_once(
    pg_engine: Engine, tmp_path: Path
) -> None:
    store, log = SqlAlchemyJobStore(pg_engine), tmp_path / "worker.log"
    owner, jobs = queued_pipeline(pg_engine, tmp_path / "shop")

    def running() -> set[str]:
        return {kind for kind, job in jobs.items() if store.get(owner, job).state == "running"}

    with pg_engine.begin() as connection:
        # Killing the process also costs sibling stages an attempt; this test is not about limits.
        connection.execute(text("UPDATE background_jobs SET max_attempts=5 WHERE max_attempts=3"))
    unkilled = {kind: table for kind, table in PUBLISHES.items() if kind != "snapshot.create"}
    while unkilled:
        by_table = {table: kind for kind, table in unkilled.items()}
        with held(pg_engine, *by_table) as blocked, worker(pg_engine, log) as process:
            until(blocked, process=process)
            assert not _failed(store, owner, jobs)
            victims = {by_table[table] for table in blocked()}
            process.kill()
            process.wait(10)
        assert victims <= running()
        assert all(rows(pg_engine, table) == 0 for table in unkilled.values())
        until(lambda: store.reap() is not None and not running(), 15)
        for kind in victims:
            assert store.get(owner, jobs[kind]).error_code == "JOB_LEASE_EXPIRED"
            del unkilled[kind]
        run_now(pg_engine)
    with worker(pg_engine, log, "--once") as process:
        assert process.wait(60) == 0, log.read_text()
    for kind, table in PUBLISHES.items():
        job = store.get(owner, jobs[kind])
        assert job.state == "succeeded", (kind, job.error_code)
        assert job.attempt == 1 if kind == "snapshot.create" else job.attempt >= 2
        assert rows(pg_engine, table) == 1, table


def test_sigkill_during_a_snapshot_is_reported_as_unknown_and_not_repeated(
    pg_engine: Engine, tmp_path: Path
) -> None:
    store, log = SqlAlchemyJobStore(pg_engine), tmp_path / "worker.log"
    owner, jobs = queued_pipeline(pg_engine, tmp_path / "shop")
    with held(pg_engine, "project_versions") as blocked, worker(pg_engine, log) as process:
        until(blocked, process=process)
        process.kill()
        process.wait(10)
    until(lambda: store.reap(), 15)
    job = store.get(owner, jobs["snapshot.create"])
    assert (job.state, job.error_code) == ("dead", "OUTCOME_UNKNOWN")
    assert {store.get(owner, j).state for j in jobs.values()} == {"dead", "dependency_failed"}
    assert rows(pg_engine, "project_versions") == 0


def test_a_worker_frozen_past_its_lease_cannot_publish_when_it_resumes(
    pg_engine: Engine, tmp_path: Path
) -> None:
    store, log = SqlAlchemyJobStore(pg_engine), tmp_path / "worker.log"
    owner, jobs = queued_pipeline(pg_engine, tmp_path / "shop")
    job = jobs["structure.analyze"]
    with worker(pg_engine, log) as process:
        with held(pg_engine, "structural_analyses") as blocked:
            until(blocked, process=process)
            process.send_signal(signal.SIGSTOP)
        until(lambda: store.reap(), 15)
        assert store.get(owner, job).state == "ready"
        with pg_engine.begin() as connection:  # keep it from being claimed again for now
            connection.execute(
                text("UPDATE background_jobs SET run_at=clock_timestamp()+interval '1 hour'")
            )
        process.send_signal(signal.SIGCONT)
        until(lambda: b"lost its lease" in log.read_bytes())
        assert rows(pg_engine, "structural_analyses") == 0
        assert [e.kind for e in store.events(owner, job, 0, 50)][-1] == "rescheduled"
        run_now(pg_engine)
        until(lambda: store.get(owner, jobs["flow.build"]).state == "succeeded", 60)
        assert rows(pg_engine, "structural_analyses") == 1
        process.send_signal(signal.SIGTERM)
        assert process.wait(20) == 0
    assert "lost 1" in log.read_text()


def test_sigterm_finishes_the_running_job_and_starts_nothing_new(
    pg_engine: Engine, tmp_path: Path
) -> None:
    store, log = SqlAlchemyJobStore(pg_engine), tmp_path / "worker.log"
    owner, jobs = queued_pipeline(pg_engine, tmp_path / "shop")
    with worker(pg_engine, log) as process:
        with held(pg_engine, "structural_analyses") as blocked:
            until(blocked, process=process)
            process.send_signal(signal.SIGTERM)
            until(lambda: not store.workers().workers or store.workers().workers[0].draining)
        assert process.wait(30) == 0, log.read_text()
    assert store.get(owner, jobs["structure.analyze"]).state == "succeeded"
    waiting = store.get(owner, jobs["content.process"])
    assert (waiting.state, waiting.attempt, waiting.waiting_reason) == ("ready", 0, "no_worker")
    assert store.workers().workers == ()


def test_the_worker_survives_losing_every_database_connection(
    pg_engine: Engine, tmp_path: Path
) -> None:
    """Stands in for a server restart: every session of the worker is terminated mid-job."""
    store, log = SqlAlchemyJobStore(pg_engine), tmp_path / "worker.log"
    owner, jobs = queued_pipeline(pg_engine, tmp_path / "shop")
    with worker(pg_engine, log) as process:
        with held(pg_engine, "processing_runs") as blocked:
            until(blocked, process=process)
            with pg_engine.connect() as connection:
                keep = connection.scalar(text("SELECT pg_backend_pid()"))
                connection.execute(
                    text(
                        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                        "WHERE datname=current_database() AND pid<>:keep AND pid NOT IN "
                        "(SELECT pid FROM pg_locks WHERE relation='processing_runs'::regclass "
                        "AND mode='ShareLock' AND granted)"
                    ),
                    {"keep": keep},
                )
        until(lambda: _forward(pg_engine, store, owner, jobs["flow.build"]) == "succeeded", 60)
        assert process.poll() is None
    assert rows(pg_engine, "processing_runs") == 1


def _forward(engine: Engine, store: SqlAlchemyJobStore, owner: UUID, job: UUID) -> str:
    run_now(engine)
    return store.get(owner, job).state


# --------------------------------------------------------------------------- in-process rules


class Handler:
    kind = "content.process"
    job_class = "structural"
    max_attempts = 2

    def __init__(self, timeout: float = 60) -> None:
        self.timeout = timeout
        self.entered, self.leave = Event(), Event()

    def execute(self, project: UUID, payload: JobPayload, context: object) -> JobResult:
        self.entered.set()
        self.leave.wait(20)
        return JobResult(outcome="completed")


def _worker(engine: Engine, handler: Handler, **limits: float) -> Worker:
    return Worker(
        SqlAlchemyJobStore(engine),
        JobRegistry((handler,)),  # type: ignore[arg-type]
        lambda guard: None,
        frozenset({"structural"}),
        WorkerLimits(heartbeat_seconds=0.1, poll_seconds=0.02, **limits),  # type: ignore[arg-type]
    )


def _only(store: SqlAlchemyJobStore, owner: UUID) -> Job:
    return store.page(owner, state=None, kind=None, group=None, cursor=None, limit=1).items[0]


def test_heartbeats_outlive_the_lease_and_a_stuck_attempt_is_released_at_its_time_limit(
    pg_engine: Engine,
) -> None:
    from threading import Thread

    owner, store = project(pg_engine), SqlAlchemyJobStore(pg_engine)
    add(store, owner, spec())
    slow, stop = Handler(), Event()
    thread = Thread(target=_worker(pg_engine, slow, lease_seconds=0.6).run, args=(stop,))
    thread.start()
    assert slow.entered.wait(10)
    time.sleep(1.5)
    assert store.reap() == 0 and _only(store, owner).attempt == 1
    slow.leave.set()
    until(lambda: _only(store, owner).state == "succeeded")
    stop.set()
    thread.join(10)

    add(store, owner, spec())
    stuck, stop = Handler(timeout=0.4), Event()
    thread = Thread(target=_worker(pg_engine, stuck, drain_seconds=5).run, args=(stop,))
    thread.start()
    until(lambda: _only(store, owner).error_code == "JOB_TIMEOUT")
    stuck.leave.set()
    stop.set()
    thread.join(10)
    released = _only(store, owner)
    assert (released.state, released.result, released.attempt) == ("ready", None, 1)


def test_a_heartbeat_after_the_outcome_is_recorded_is_not_a_lost_lease(pg_engine: Engine) -> None:
    class Slow(SqlAlchemyJobStore):
        """Returns late from a committed outcome, so heartbeats see a job without a lease."""

        def __init__(self, engine: Engine) -> None:
            super().__init__(engine)
            self.answers: list[str] = []

        def settle(self, claim: Claim, outcome: Settlement) -> None:
            super().settle(claim, outcome)
            time.sleep(0.5)

        def heartbeat(self, claim: Claim, ttl: float) -> Heartbeat:
            self.answers.append(answer := super().heartbeat(claim, ttl))
            return answer

    owner, store = project(pg_engine), Slow(pg_engine)
    add(store, owner, spec())
    quick = Handler()
    quick.leave.set()
    worker = _worker(pg_engine, quick)
    worker._store = store
    summary = worker.run(Event(), once=True)
    assert "lost" in store.answers
    assert (summary.succeeded, summary.lost, summary.rescheduled) == (1, 0, 0)


def test_an_undeclared_error_is_final_and_leaks_no_message(
    pg_engine: Engine, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Migrating in this process ran Alembic's fileConfig, which disables existing loggers.
    monkeypatch.setattr(jobs_worker.log, "disabled", False)

    class Broken(Handler):
        def execute(self, project: UUID, payload: JobPayload, context: object) -> JobResult:
            raise KeyError("def secret_source(): ...")

    owner, store = project(pg_engine), SqlAlchemyJobStore(pg_engine)
    add(store, owner, spec())
    summary = _worker(pg_engine, Broken()).run(Event(), once=True)
    assert summary.failed == 1
    assert (_only(store, owner).state, _only(store, owner).error_code) == (
        "dead", "JOB_INTERNAL_ERROR",
    )  # fmt: skip
    assert "KeyError at test_job_worker.py" in caplog.text
    assert "secret_source" not in caplog.text


def test_a_worker_refuses_classes_without_handlers(pg_engine: Engine) -> None:
    with pytest.raises(ValueError, match="vm"):
        Worker(
            SqlAlchemyJobStore(pg_engine),
            JobRegistry((Handler(),)),  # type: ignore[arg-type]
            lambda guard: None,
            frozenset({"vm"}),
            WorkerLimits(),
        )
