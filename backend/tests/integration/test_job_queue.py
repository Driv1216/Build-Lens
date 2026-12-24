"""Stage 39 queue rules against real PostgreSQL: claims, leases, fences, dependencies, guard."""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, text

from buildlens.application.jobs import (
    Group,
    JobCancelledError,
    JobConflictError,
    JobLeaseLostError,
    JobLimitError,
    JobNotFoundError,
)
from buildlens.application.projects import ProjectNotFoundError
from buildlens.domain.jobs import Settlement
from buildlens.infrastructure.cross_process_lock import CrossProcessLock
from buildlens.infrastructure.persistence.jobs import (
    PublicationGuard,
    SqlAlchemyJobStore,
    guarded_session_factory,
)
from tests.jobs_support import DONE, add, claim, dead, expire_leases, project, run_now, spec

pytestmark = pytest.mark.integration


@pytest.fixture
def store(pg_engine: Engine) -> SqlAlchemyJobStore:
    return SqlAlchemyJobStore(pg_engine)


def test_concurrent_claims_are_distinct_and_never_exceed_the_class_capacity(
    pg_engine: Engine, store: SqlAlchemyJobStore
) -> None:
    owner = project(pg_engine)
    store.register(uuid4(), frozenset({"structural"}), "test", 3)
    add(store, owner, *(spec() for _ in range(60)))
    add(store, owner, *(spec(job_class="local_ml") for _ in range(10)))
    seen: list[UUID] = []
    live: Counter[str] = Counter()
    peak: Counter[str] = Counter()
    lock = Lock()

    def drain(_: int) -> None:
        worker, idle = uuid4(), 0
        while idle < 30:
            got = store.claim(worker, "local_ml", 30) or store.claim(worker, "structural", 30)
            if got is None:
                idle += 1
                continue
            idle = 0
            with lock:
                seen.append(got.id)
                live[got.job_class] += 1
                peak[got.job_class] = max(peak[got.job_class], live[got.job_class])
            with lock:
                live[got.job_class] -= 1
            store.settle(got, DONE)

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(drain, range(8)))
    assert len(seen) == len(set(seen)) == 70
    assert peak["local_ml"] == 1 and peak["structural"] <= 3
    # The cap itself, without timing: a fourth claim is refused while three run.
    add(store, owner, *(spec() for _ in range(4)))
    held = [claim(store) for _ in range(3)]
    assert store.claim(uuid4(), "structural", 30) is None
    store.settle(held[0], DONE)
    assert store.claim(uuid4(), "structural", 30) is not None


def test_replaying_a_request_returns_the_job_and_reusing_its_id_conflicts(
    pg_engine: Engine, store: SqlAlchemyJobStore
) -> None:
    owner, request, snapshot = project(pg_engine), uuid4(), uuid4()
    first = add(store, owner, spec(request=request, snapshot=snapshot))[0]
    store.settle(claim(store), DONE)
    again = add(store, owner, spec(request=request, snapshot=snapshot))[0]
    assert (again.id, again.state) == (first.id, "succeeded")
    with pytest.raises(JobConflictError) as caught:
        add(store, owner, spec(request=request))
    assert caught.value.code == "JOB_REQUEST_CONFLICT"
    with pytest.raises(ProjectNotFoundError):
        add(store, uuid4(), spec())


def test_simultaneous_identical_submissions_create_one_job(
    pg_engine: Engine, store: SqlAlchemyJobStore
) -> None:
    owner, one = project(pg_engine), spec()
    with ThreadPoolExecutor(6) as pool:
        jobs = list(pool.map(lambda _: add(store, owner, one)[0].id, range(6)))
    assert set(jobs) == {one.request.request}
    assert (
        len(store.page(owner, state=None, kind=None, group=None, cursor=None, limit=9).items) == 1
    )


def test_a_stale_attempt_cannot_beat_report_or_settle(
    pg_engine: Engine, store: SqlAlchemyJobStore
) -> None:
    owner = project(pg_engine)
    job = add(store, owner, spec())[0]
    old = claim(store)
    assert store.heartbeat(old, 30) == "live"
    expire_leases(pg_engine)
    assert store.heartbeat(old, 30) == "lost"
    assert store.reap() == 1 and store.reap() == 0
    run_now(pg_engine)
    new = claim(store, worker=uuid4())
    assert (new.id, new.fence, new.attempt) == (job.id, old.fence + 1, 2)
    for late in (
        lambda: store.progress(old, "processing", "running"),
        lambda: store.settle(old, DONE),
    ):
        with pytest.raises(JobLeaseLostError):
            late()
    store.settle(new, DONE)
    assert store.get(owner, job.id).state == "succeeded"
    assert [e.kind for e in store.events(owner, job.id, 0, 50)] == [
        "submitted", "claimed", "rescheduled", "claimed", "settled",
    ]  # fmt: skip


def test_attempts_are_bounded_and_only_the_exact_dead_job_can_be_retried_once(
    pg_engine: Engine, store: SqlAlchemyJobStore
) -> None:
    owner = project(pg_engine)
    job = add(store, owner, spec(attempts=2))[0]
    store.settle(claim(store), Settlement(kind="retry", code="FLAKY"))
    waiting = store.get(owner, job.id)
    assert (waiting.state, waiting.error_code) == ("ready", "FLAKY")
    assert waiting.run_at > waiting.created_at
    assert store.claim(uuid4(), "structural", 30) is None
    run_now(pg_engine)
    claim(store)
    expire_leases(pg_engine)
    store.reap()
    assert store.get(owner, job.id).error_code == "JOB_LEASE_EXPIRED"
    request = uuid4()
    with pytest.raises(JobConflictError):
        store.retry(owner, job.id, request, "0" * 64)
    revived = store.retry(owner, job.id, request, job.fingerprint)
    assert (revived.state, revived.max_attempts) == ("ready", 3)
    assert store.retry(owner, job.id, request, job.fingerprint).max_attempts == 3
    store.settle(claim(store), Settlement(kind="retry", code="FLAKY"))
    assert store.get(owner, job.id).state == "dead"


def test_busy_does_not_consume_an_attempt(pg_engine: Engine, store: SqlAlchemyJobStore) -> None:
    owner = project(pg_engine)
    job = add(store, owner, spec(attempts=1))[0]
    for _ in range(3):
        store.settle(claim(store), Settlement(kind="busy", code="STAGE_BUSY"))
        run_now(pg_engine)
    assert store.get(owner, job.id).attempt == 0
    store.settle(claim(store), DONE)


def test_unstarted_jobs_expire_and_an_interrupted_snapshot_is_never_repeated(
    pg_engine: Engine, store: SqlAlchemyJobStore
) -> None:
    owner = project(pg_engine)
    old = add(store, owner, spec())[0]
    with pg_engine.begin() as connection:
        connection.execute(text("UPDATE background_jobs SET expires_at=clock_timestamp()"))
    assert store.claim(uuid4(), "structural", 30) is None
    store.reap()
    assert store.get(owner, old.id).error_code == "JOB_EXPIRED"
    snapshot = add(store, owner, spec(attempts=3))[0]
    with pg_engine.begin() as connection:
        connection.execute(
            text("UPDATE background_jobs SET kind='snapshot.create' WHERE id=:id"),
            {"id": snapshot.id},
        )
    claim(store)
    expire_leases(pg_engine)
    store.reap()
    with pg_engine.connect() as connection:
        row = connection.execute(
            text("SELECT state,error_code FROM background_jobs WHERE id=:id"), {"id": snapshot.id}
        ).one()
    assert tuple(row) == ("dead", "OUTCOME_UNKNOWN")


@pytest.mark.parametrize(
    ("policy", "child_state", "grandchild_state"),
    [("succeeded", "dependency_failed", "dependency_failed"), ("settled", "ready", "blocked")],
)
def test_concurrent_fan_in_with_one_failure(
    pg_engine: Engine,
    store: SqlAlchemyJobStore,
    policy: str,
    child_state: str,
    grandchild_state: str,
) -> None:
    owner = project(pg_engine)
    store.register(uuid4(), frozenset({"structural"}), "test", 8)
    for _ in range(12):
        parents = add(store, owner, *(spec() for _ in range(3)))
        child = add(store, owner, spec(*(p.id for p in parents), policy=policy))[0]
        # Depends on the child and directly on a parent, so both cascades reach it.
        grandchild = add(store, owner, spec(child.id, parents[0].id))[0]
        assert (child.state, child.waiting_reason) == ("blocked", "dependencies")
        claims = [claim(store) for _ in parents]
        with ThreadPoolExecutor(3) as pool:
            list(pool.map(store.settle, claims, [DONE, dead(), DONE]))
        assert store.get(owner, child.id).state == child_state
        assert store.get(owner, grandchild.id).state == grandchild_state
        store.cancel(owner, child.id, uuid4()) if child_state == "ready" else None


def test_reaper_and_cancel_release_children_through_the_same_transition(
    pg_engine: Engine, store: SqlAlchemyJobStore
) -> None:
    owner = project(pg_engine)
    parent = add(store, owner, spec(attempts=1))[0]
    child = add(store, owner, spec(parent.id))[0]
    claim(store)
    expire_leases(pg_engine)
    store.reap()
    assert store.get(owner, child.id).state == "dependency_failed"
    assert add(store, owner, spec(parent.id))[0].state == "dependency_failed"
    assert add(store, owner, spec(parent.id, policy="settled"))[0].state == "ready"
    waiting = add(store, owner, spec())[0]
    dependent = add(store, owner, spec(waiting.id))[0]
    request = uuid4()
    assert store.cancel(owner, waiting.id, request).state == "cancelled"
    assert store.cancel(owner, waiting.id, request).state == "cancelled"
    assert store.get(owner, dependent.id).state == "dependency_failed"
    with pytest.raises(JobConflictError):
        store.cancel(owner, waiting.id, uuid4())


def test_dependencies_must_already_exist_in_the_same_project(
    pg_engine: Engine, store: SqlAlchemyJobStore
) -> None:
    owner, other = project(pg_engine), project(pg_engine)
    foreign = add(store, other, spec())[0]
    later = spec()
    for request in (spec(foreign.id), spec(later.request.request)):
        with pytest.raises(JobConflictError) as caught:
            add(store, owner, request, later)
        assert caught.value.code == "JOB_DEPENDENCY_UNKNOWN"
    assert store.unfinished(owner) == ()
    with pytest.raises(JobNotFoundError):
        store.get(owner, foreign.id)
    with pytest.raises(JobNotFoundError):
        store.cancel(owner, foreign.id, uuid4())
    assert store.events(owner, foreign.id, 0, 10) == ()


def test_pending_limit_and_one_unfinished_pipeline_per_project(
    pg_engine: Engine, store: SqlAlchemyJobStore
) -> None:
    owner = project(pg_engine)
    group = Group(uuid4(), "a" * 64, exclusive=True)
    created = store.enqueue(owner, (spec(), spec()), group, 2)
    with pytest.raises(JobLimitError):
        store.enqueue(owner, (spec(),), None, 2)
    with pytest.raises(JobConflictError) as caught:
        store.enqueue(owner, (spec(),), Group(uuid4(), "b" * 64, exclusive=True), 100)
    assert caught.value.code == "PIPELINE_ACTIVE"
    assert [job.id for job in store.group(owner, group)] == [job.id for job in created]
    with pytest.raises(JobConflictError):
        store.group(owner, Group(group.id, "c" * 64))


def test_listing_filters_pages_and_explains_why_a_job_waits(
    pg_engine: Engine, store: SqlAlchemyJobStore
) -> None:
    owner = project(pg_engine)
    jobs = add(store, owner, *(spec() for _ in range(5)))
    assert {job.waiting_reason for job in jobs} == {"no_worker"}
    worker = uuid4()
    store.register(worker, frozenset({"structural"}), "test", 1)
    assert store.get(owner, jobs[0].id).waiting_reason == "queued"
    claim(store)
    assert store.get(owner, jobs[1].id).waiting_reason == "capacity"
    first = store.page(owner, state="ready", kind=None, group=None, cursor=None, limit=3)
    assert first.next_cursor is not None
    rest = store.page(
        owner, state="ready", kind=None, group=None, cursor=int(first.next_cursor), limit=3
    )
    assert [j.id for j in (*first.items, *rest.items)] == [j.id for j in reversed(jobs[1:])]
    assert rest.next_cursor is None
    report = store.workers()
    assert [w.live for w in report.workers] == [True]
    structural = next(c for c in report.classes if c.name == "structural")
    assert (structural.capacity, structural.running, structural.ready) == (1, 1, 4)
    store.seen(worker, stopped=True)
    assert store.workers().workers == ()
    assert store.get(owner, jobs[1].id).waiting_reason == "no_worker"


def _committed(engine: Engine) -> int:
    with engine.connect() as connection:
        return int(connection.execute(text("SELECT count(*) FROM native")).scalar_one())


def test_guard_refuses_commits_after_expiry_theft_and_cancellation(
    pg_engine: Engine, store: SqlAlchemyJobStore
) -> None:
    owner = project(pg_engine)
    with pg_engine.begin() as connection:
        connection.execute(text("CREATE TABLE native (x int)"))
    insert = text("INSERT INTO native VALUES (1)")
    job = add(store, owner, spec(attempts=5))[0]
    held = claim(store)
    guard = PublicationGuard(held)
    factory = guarded_session_factory(pg_engine, guard)
    with factory.begin() as session:
        session.execute(insert)
    assert _committed(pg_engine) == 1
    # The lease expires while the transaction is open, then another worker takes the job.
    with pytest.raises(JobLeaseLostError), factory.begin() as session:
        session.execute(insert)
        expire_leases(pg_engine)
        store.reap()
        run_now(pg_engine)
        second = claim(store, worker=uuid4())
    assert (_committed(pg_engine), guard.refused) == (1, "lost")
    cancelled = PublicationGuard(second)
    store.cancel(owner, job.id, uuid4())
    assert store.heartbeat(second, 30) == "cancel_requested"
    with (
        pytest.raises(JobCancelledError),
        guarded_session_factory(pg_engine, cancelled).begin() as session,
    ):
        session.execute(insert)
    assert (_committed(pg_engine), cancelled.refused) == (1, "cancel_requested")
    store.settle(second, Settlement(kind="cancelled"))
    assert store.get(owner, job.id).state == "cancelled"


def test_cancel_after_the_work_committed_still_reports_success(
    pg_engine: Engine, store: SqlAlchemyJobStore
) -> None:
    owner = project(pg_engine)
    job = add(store, owner, spec())[0]
    held = claim(store)
    assert store.cancel(owner, job.id, uuid4()).cancel_requested
    store.settle(held, DONE)
    assert store.get(owner, job.id).state == "succeeded"


def test_cross_process_lock_excludes_other_holders_and_survives_a_killed_session(
    pg_engine: Engine,
) -> None:
    from sqlalchemy import create_engine

    engines = [create_engine(pg_engine.url, isolation_level="AUTOCOMMIT") for _ in range(2)]
    one, two = (CrossProcessLock(engine, "x") for engine in engines)
    other = CrossProcessLock(engines[1], "y")
    try:
        assert one.acquire(blocking=False) and one.locked()
        assert not one.acquire(blocking=False)
        assert not two.acquire(blocking=False) and not two.locked()
        assert not two.acquire(timeout=0.12)
        assert other.acquire(blocking=False)
        other.release()
        one.release()
        with two:
            assert not one.acquire(blocking=False)
        assert one.acquire(blocking=False)
        with pg_engine.begin() as connection:
            connection.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_locks WHERE locktype='advisory' "
                    "AND database=(SELECT oid FROM pg_database WHERE datname=current_database())"
                )
            )
        assert two.acquire(timeout=5)
        one.release()
        assert not one.locked()
        assert not one.acquire(blocking=False)
        two.release()
    finally:
        for engine in engines:
            engine.dispose()


def test_downgrade_refuses_to_discard_retained_jobs(
    pg_engine: Engine, store: SqlAlchemyJobStore
) -> None:
    from pathlib import Path

    from alembic.config import Config

    from alembic import command

    config = Config(str(Path(__file__).parents[2] / "alembic.ini"))
    config.set_main_option("script_location", str(Path(__file__).parents[2] / "alembic"))
    owner = project(pg_engine)
    add(store, owner, spec())
    with pytest.raises(Exception, match="Refusing to discard retained evidence"):
        command.downgrade(config, "0044_reviews")
