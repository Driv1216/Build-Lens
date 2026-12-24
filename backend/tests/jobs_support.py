"""Shared builders for the Stage 39 queue tests."""

from __future__ import annotations

from uuid import UUID, uuid4

from sqlalchemy import Engine, text

from buildlens.application.jobs import Group, JobSpec
from buildlens.domain.jobs import (
    Claim,
    Job,
    JobClass,
    JobRequest,
    JobResult,
    ProjectBuild,
    Settlement,
)
from buildlens.infrastructure.persistence.jobs import SqlAlchemyJobStore

WORKER = UUID(int=7)
DONE = Settlement(kind="succeeded", result=JobResult(outcome="completed"))


def dead(code: str = "BROKEN") -> Settlement:
    return Settlement(kind="dead", code=code)


def project(engine: Engine, root: str | None = None) -> UUID:
    identifier = uuid4()
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO projects (id,name,root_path,created_at,updated_at) "
                "VALUES (:id,'jobs',:root,now(),now())"
            ),
            {"id": identifier, "root": root or f"/tmp/{identifier}"},
        )
    return identifier


def spec(
    *after: UUID,
    job_class: JobClass = "structural",
    attempts: int = 3,
    policy: str = "succeeded",
    request: UUID | None = None,
    snapshot: UUID | None = None,
) -> JobSpec:
    return JobSpec(
        JobRequest(
            request=request or uuid4(),
            payload=ProjectBuild(kind="content.process", snapshot=snapshot or uuid4()),
            after=after,
            dependency_policy=policy,
        ),
        job_class,
        attempts,
    )


def add(
    store: SqlAlchemyJobStore, owner: UUID, *specs: JobSpec, group: Group | None = None
) -> tuple[Job, ...]:
    return store.enqueue(owner, specs, group, 1000)


def claim(
    store: SqlAlchemyJobStore,
    job_class: JobClass = "structural",
    ttl: float = 30,
    worker: UUID = WORKER,
) -> Claim:
    value = store.claim(worker, job_class, ttl)
    assert value is not None
    return value


def run_now(engine: Engine) -> None:
    """Skip backoff without touching any other state.

    One transaction per row: a live worker locks a job and then its children, so holding several
    rows here could deadlock with it.
    """
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        for job in connection.scalars(text("SELECT id FROM background_jobs")).all():
            connection.execute(
                text("UPDATE background_jobs SET run_at=clock_timestamp() WHERE id=:id"),
                {"id": job},
            )


def expire_leases(engine: Engine) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE background_jobs SET lease_until=clock_timestamp()-interval '1 second' "
                "WHERE state='running'"
            )
        )
