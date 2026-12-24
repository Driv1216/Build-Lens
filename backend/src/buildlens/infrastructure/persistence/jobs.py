"""PostgreSQL job queue: leases, fences, dependencies and the publication guard.

Every time comparison uses the database clock. Transitions that can touch another job take one
per-project transaction lock first, so fan-in counts and cascades are never raced; claims,
heartbeats, progress and guarded commits lock only their own job row.
"""

from __future__ import annotations

import json
import random
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, Engine, RowMapping, event, text
from sqlalchemy.orm import Session, sessionmaker

from buildlens.application.jobs import (
    Group,
    Heartbeat,
    JobCancelledError,
    JobConflictError,
    JobLeaseLostError,
    JobLimitError,
    JobNotFoundError,
    JobSpec,
)
from buildlens.application.projects import ProjectNotFoundError
from buildlens.domain.jobs import (
    TERMINAL,
    UNREPEATABLE,
    Claim,
    ClassView,
    Job,
    JobClass,
    JobEvent,
    JobKind,
    JobPage,
    JobResult,
    JobState,
    ProjectBuild,
    Settlement,
    WorkerReport,
    WorkerView,
)

JOB_TTL_SECONDS = 24 * 3600
WORKER_LIVE_SECONDS = 30
BACKOFF_CAP_SECONDS = 300

_LIVE_WORKER = (
    "w.stopped_at IS NULL AND NOT w.draining "
    f"AND w.seen_at > clock_timestamp() - interval '{WORKER_LIVE_SECONDS} seconds'"
)
_OWNED = (
    "project_id=:project AND id=:id AND worker_id=:worker AND fence=:fence "
    "AND state='running' AND lease_until > clock_timestamp()"
)
_VIEW = f"""SELECT j.*,
    ARRAY(SELECT d.parent FROM background_job_dependencies d
          WHERE d.project_id=j.project_id AND d.child=j.id ORDER BY d.parent) AS after,
    CASE WHEN j.state='blocked' THEN 'dependencies'
         WHEN j.state<>'ready' THEN NULL
         WHEN j.run_at > clock_timestamp() THEN 'backoff'
         WHEN NOT EXISTS (SELECT 1 FROM background_workers w
                          WHERE j.class = ANY(w.classes) AND {_LIVE_WORKER}) THEN 'no_worker'
         WHEN (SELECT count(*) FROM background_jobs r
               WHERE r.class=j.class AND r.state='running')
              >= (SELECT c.capacity FROM job_classes c WHERE c.name=j.class) THEN 'capacity'
         ELSE 'queued' END AS waiting_reason
    FROM background_jobs j"""


def _job(row: RowMapping) -> Job:
    job: Job = Job.model_validate(
        {
            "project_id": row["project_id"],
            "id": row["id"],
            "group": row["group_id"],
            "kind": row["kind"],
            "job_class": row["class"],
            "state": row["state"],
            "waiting_reason": row["waiting_reason"],
            "payload": row["payload"],
            "fingerprint": row["fingerprint"],
            "after": tuple(row["after"]),
            "dependency_policy": row["dependency_policy"],
            "attempt": row["attempt"],
            "max_attempts": row["max_attempts"],
            "cancel_requested": row["cancel_requested"],
            "result": row["result"],
            "error_code": row["error_code"],
            "created_at": row["created_at"],
            "run_at": row["run_at"],
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
            "expires_at": row["expires_at"],
        }
    )
    return job


def _backoff(attempt: int) -> float:
    delay: float = min(BACKOFF_CAP_SECONDS, 5 * 2.0 ** max(0, attempt - 1))
    return delay * random.uniform(0.5, 1.5)


class SqlAlchemyJobStore:
    """Implements both the operator and the worker port over one engine."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    # ------------------------------------------------------------------ shared transitions

    @staticmethod
    def _serialize(connection: Connection, project: UUID) -> None:
        connection.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"buildlens.jobs:{project}"},
        )

    @staticmethod
    def _event(
        connection: Connection, project: UUID, job: UUID, kind: str, attempt: int, **detail: Any
    ) -> None:
        """The caller holds the job row, so sequences commit in order for one job."""
        connection.execute(
            text(
                "INSERT INTO background_job_events (project_id,job_id,kind,attempt,payload) "
                "VALUES (:project,:job,:kind,:attempt,cast(:payload AS jsonb))"
            ),
            {
                "project": project,
                "job": job,
                "kind": kind,
                "attempt": attempt,
                "payload": _json(detail),
            },
        )

    def _finish(
        self,
        connection: Connection,
        project: UUID,
        job: UUID,
        state: JobState,
        code: str | None = None,
        result: JobResult | None = None,
    ) -> None:
        """The only way into a terminal state; it always releases or fails the children."""
        attempt = connection.execute(
            text(
                "UPDATE background_jobs SET state=:state,error_code=:code,"
                "result=cast(:result AS jsonb),finished_at=clock_timestamp(),"
                "worker_id=NULL,lease_until=NULL WHERE project_id=:project AND id=:id "
                "AND state IN ('blocked','ready','running') RETURNING attempt"
            ),
            {
                "project": project,
                "id": job,
                "state": state,
                "code": code,
                "result": result.model_dump_json() if result else None,
            },
        ).scalar_one()
        self._event(connection, project, job, "settled", attempt, state=state, code=code)
        children = (
            connection.execute(
                text(
                    "SELECT id FROM background_jobs WHERE project_id=:project AND state='blocked' "
                    "AND id IN (SELECT child FROM background_job_dependencies "
                    "WHERE project_id=:project AND parent=:id) ORDER BY id FOR UPDATE"
                ),
                {"project": project, "id": job},
            )
            .scalars()
            .all()
        )
        for child in children:
            row = connection.execute(
                text(
                    "UPDATE background_jobs SET waiting=waiting-1,"
                    "failed_dependencies=failed_dependencies+:failed "
                    "WHERE project_id=:project AND id=:id AND state='blocked' "
                    "RETURNING waiting,failed_dependencies,dependency_policy"
                ),
                {"project": project, "id": child, "failed": int(state != "succeeded")},
            ).first()
            if row is None:  # an earlier sibling's failure already cascaded to this child
                continue
            if row.failed_dependencies and row.dependency_policy == "succeeded":
                self._finish(connection, project, child, "dependency_failed", "DEPENDENCY_FAILED")
            elif row.waiting == 0:
                connection.execute(
                    text(
                        "UPDATE background_jobs SET state='ready',run_at=clock_timestamp() "
                        "WHERE project_id=:project AND id=:id"
                    ),
                    {"project": project, "id": child},
                )

    def _reschedule(
        self, connection: Connection, row: RowMapping, code: str, *, busy: bool
    ) -> None:
        delay = random.uniform(5, 10) if busy else _backoff(row["attempt"])
        connection.execute(
            text(
                "UPDATE background_jobs SET state='ready',worker_id=NULL,lease_until=NULL,"
                "attempt=attempt-:refund,error_code=:code,"
                "run_at=clock_timestamp()+make_interval(secs=>:delay) "
                "WHERE project_id=:project AND id=:id"
            ),
            {
                "project": row["project_id"],
                "id": row["id"],
                "refund": int(busy),
                "code": code,
                "delay": delay,
            },
        )
        self._event(
            connection,
            row["project_id"],
            row["id"],
            "rescheduled",
            row["attempt"],
            code=code,
            delay_seconds=round(delay),
        )

    # ------------------------------------------------------------------ operator port

    def enqueue(
        self, project: UUID, specs: Sequence[JobSpec], group: Group | None, max_pending: int
    ) -> tuple[Job, ...]:
        with self._engine.begin() as connection:
            return self._enqueue(connection, project, specs, group, max_pending)

    def enqueue_within(
        self,
        transaction: Any,
        project: UUID,
        specs: Sequence[JobSpec],
        group: Group | None,
        max_pending: int,
    ) -> tuple[Job, ...]:
        """``transaction`` is the caller's SQLAlchemy session."""
        return self._enqueue(transaction.connection(), project, specs, group, max_pending)

    def _enqueue(
        self,
        connection: Connection,
        project: UUID,
        specs: Sequence[JobSpec],
        group: Group | None,
        max_pending: int,
    ) -> tuple[Job, ...]:
        ids = [spec.request.request for spec in specs]
        if len(set(ids)) != len(ids):
            raise JobConflictError("JOB_REQUEST_CONFLICT", "A request id is repeated.")
        self._serialize(connection, project)
        if not connection.execute(
            text("SELECT 1 FROM projects WHERE id=:project"), {"project": project}
        ).first():
            raise ProjectNotFoundError("Project was not found.")
        known: dict[UUID, str] = {
            row.id: row.fingerprint
            for row in connection.execute(
                text(
                    "SELECT id,fingerprint FROM background_jobs "
                    "WHERE project_id=:project AND id=ANY(:ids)"
                ),
                {"project": project, "ids": ids},
            )
        }
        if known:
            if known != {spec.request.request: spec.request.fingerprint for spec in specs}:
                raise JobConflictError(
                    "JOB_REQUEST_CONFLICT", "This request id was used for different work."
                )
            return self._views(connection, project, ids)
        if group is not None and group.exclusive:
            active = connection.execute(
                text(
                    "SELECT 1 FROM background_jobs WHERE project_id=:project "
                    "AND group_id IS NOT NULL AND kind NOT LIKE 'verification.%' "
                    "AND state IN ('blocked','ready','running')"
                ),
                {"project": project},
            ).first()
            if active:
                raise JobConflictError(
                    "PIPELINE_ACTIVE", "A pipeline for this project has not finished."
                )
        pending = connection.execute(
            text(
                "SELECT count(*) FROM background_jobs WHERE project_id=:project "
                "AND state IN ('blocked','ready','running')"
            ),
            {"project": project},
        ).scalar_one()
        if pending + len(specs) > max_pending:
            raise JobLimitError("Too many unfinished jobs for this project.")
        for spec in specs:
            self._insert(connection, project, spec, group)
        return self._views(connection, project, ids)

    def _insert(
        self, connection: Connection, project: UUID, spec: JobSpec, group: Group | None
    ) -> None:
        request = spec.request
        # Parents must already exist, so a submission can never describe a cycle.
        parents = {
            row.id: row
            for row in connection.execute(
                text(
                    "SELECT id,state,kind FROM background_jobs "
                    "WHERE project_id=:project AND id=ANY(:ids)"
                ),
                {"project": project, "ids": list(request.after)},
            )
        }
        if len(parents) != len(request.after):
            raise JobConflictError(
                "JOB_DEPENDENCY_UNKNOWN", "A dependency is not an earlier job of this project."
            )
        payload = request.payload
        if (
            isinstance(payload, ProjectBuild)
            and payload.snapshot_from is not None
            and parents[payload.snapshot_from].kind != "snapshot.create"
        ):
            raise JobConflictError(
                "JOB_DEPENDENCY_UNKNOWN", "The snapshot source is not a snapshot job."
            )
        waiting = sum(row.state not in TERMINAL for row in parents.values())
        failed = sum(row.state in TERMINAL - {"succeeded"} for row in parents.values())
        connection.execute(
            text(
                "INSERT INTO background_jobs (project_id,id,kind,contract,class,payload,"
                "fingerprint,group_id,group_fingerprint,state,dependency_policy,waiting,"
                "failed_dependencies,max_attempts,expires_at) VALUES (:project,:id,:kind,:contract,"
                ":class,cast(:payload AS jsonb),:fingerprint,:group,:group_fingerprint,:state,"
                ":policy,:waiting,:failed,:attempts,"
                "clock_timestamp()+make_interval(secs=>:ttl))"
            ),
            {
                "project": project,
                "id": request.request,
                "kind": payload.kind,
                "contract": request.contract,
                "class": spec.job_class,
                "payload": payload.model_dump_json(),
                "fingerprint": request.fingerprint,
                "group": group.id if group else None,
                "group_fingerprint": group.fingerprint if group else None,
                "state": "blocked" if waiting else "ready",
                "policy": request.dependency_policy,
                "waiting": waiting,
                "failed": failed,
                "attempts": spec.max_attempts,
                "ttl": JOB_TTL_SECONDS,
            },
        )
        if parents:
            connection.execute(
                text(
                    "INSERT INTO background_job_dependencies (project_id,parent,child) "
                    "SELECT :project, parent, :child FROM unnest(cast(:parents AS uuid[])) parent"
                ),
                {"project": project, "child": request.request, "parents": list(parents)},
            )
        self._event(connection, project, request.request, "submitted", 0, work=payload.kind)
        if failed and request.dependency_policy == "succeeded":
            self._finish(
                connection, project, request.request, "dependency_failed", "DEPENDENCY_FAILED"
            )

    def group(self, project: UUID, group: Group) -> tuple[Job, ...]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT id,group_fingerprint FROM background_jobs "
                    "WHERE project_id=:project AND group_id=:group ORDER BY seq"
                ),
                {"project": project, "group": group.id},
            ).all()
            if any(row.group_fingerprint != group.fingerprint for row in rows):
                raise JobConflictError(
                    "JOB_REQUEST_CONFLICT", "This request id was used for a different plan."
                )
            return self._views(connection, project, [row.id for row in rows])

    @staticmethod
    def _views(connection: Connection, project: UUID, ids: Sequence[UUID]) -> tuple[Job, ...]:
        if not ids:
            return ()
        rows = connection.execute(
            text(f"{_VIEW} WHERE j.project_id=:project AND j.id=ANY(:ids) ORDER BY j.seq"),
            {"project": project, "ids": list(ids)},
        ).mappings()
        return tuple(_job(row) for row in rows)

    def get(self, project: UUID, job: UUID) -> Job:
        with self._engine.connect() as connection:
            found = self._views(connection, project, [job])
        if not found:
            raise JobNotFoundError("Job was not found.")
        return found[0]

    def page(
        self,
        project: UUID,
        *,
        state: JobState | None,
        kind: JobKind | None,
        group: UUID | None,
        cursor: int | None,
        limit: int,
    ) -> JobPage:
        filters = ["j.project_id=:project"]
        values: dict[str, Any] = {"project": project, "limit": limit + 1}
        for clause, name, value in (
            ("j.state=:state", "state", state),
            ("j.kind=:kind", "kind", kind),
            ("j.group_id=:group", "group", group),
            ("j.seq<:cursor", "cursor", cursor),
        ):
            if value is not None:
                filters.append(clause)
                values[name] = value
        with self._engine.connect() as connection:
            rows = (
                connection.execute(
                    text(f"{_VIEW} WHERE {' AND '.join(filters)} ORDER BY j.seq DESC LIMIT :limit"),
                    values,
                )
                .mappings()
                .all()
            )
        shown = rows[:limit]
        return JobPage(
            items=tuple(_job(row) for row in shown),
            next_cursor=str(shown[-1]["seq"]) if len(rows) > limit else None,
        )

    def unfinished(self, project: UUID) -> tuple[Job, ...]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                text(
                    f"{_VIEW} WHERE j.project_id=:project "
                    "AND j.state IN ('blocked','ready','running') ORDER BY j.seq"
                ),
                {"project": project},
            ).mappings()
            return tuple(_job(row) for row in rows)

    def events(self, project: UUID, job: UUID, after: int, limit: int) -> tuple[JobEvent, ...]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT sequence,kind,attempt,payload AS detail,at FROM background_job_events "
                    "WHERE project_id=:project AND job_id=:job AND sequence>:after "
                    "ORDER BY sequence LIMIT :limit"
                ),
                {"project": project, "job": job, "after": after, "limit": limit},
            ).mappings()
            return tuple(JobEvent.model_validate(dict(row)) for row in rows)

    def _locked(self, connection: Connection, project: UUID, job: UUID) -> RowMapping:
        self._serialize(connection, project)
        row = (
            connection.execute(
                text(
                    "SELECT * FROM background_jobs WHERE project_id=:project AND id=:id FOR UPDATE"
                ),
                {"project": project, "id": job},
            )
            .mappings()
            .first()
        )
        if row is None:
            raise JobNotFoundError("Job was not found.")
        return row

    @staticmethod
    def _handled(
        connection: Connection, project: UUID, job: UUID, kind: str, request: UUID
    ) -> bool:
        return (
            connection.execute(
                text(
                    "SELECT 1 FROM background_job_events WHERE project_id=:project "
                    "AND job_id=:job AND kind=:kind AND payload->>'request'=:request"
                ),
                {"project": project, "job": job, "kind": kind, "request": str(request)},
            ).first()
            is not None
        )

    def cancel(self, project: UUID, job: UUID, request: UUID) -> Job:
        with self._engine.begin() as connection:
            row = self._locked(connection, project, job)
            if not self._handled(connection, project, job, "cancel_requested", request):
                if row["state"] in TERMINAL:
                    raise JobConflictError("JOB_STATE_CONFLICT", "The job has already finished.")
                connection.execute(
                    text(
                        "UPDATE background_jobs SET cancel_requested=true "
                        "WHERE project_id=:project AND id=:id"
                    ),
                    {"project": project, "id": job},
                )
                self._event(
                    connection,
                    project,
                    job,
                    "cancel_requested",
                    row["attempt"],
                    request=str(request),
                )
                if row["state"] != "running":
                    self._finish(connection, project, job, "cancelled", "CANCELLED")
            return self._views(connection, project, [job])[0]

    def retry(self, project: UUID, job: UUID, request: UUID, fingerprint: str) -> Job:
        """Grant exactly one more attempt. Dependents that already failed stay failed."""
        with self._engine.begin() as connection:
            row = self._locked(connection, project, job)
            if not self._handled(connection, project, job, "retried", request):
                if row["state"] != "dead" or row["fingerprint"] != fingerprint:
                    raise JobConflictError(
                        "JOB_STATE_CONFLICT", "Only the exact dead job shown can be retried."
                    )
                connection.execute(
                    text(
                        "UPDATE background_jobs SET state='ready',max_attempts=attempt+1,"
                        "error_code=NULL,finished_at=NULL,cancel_requested=false,"
                        "run_at=clock_timestamp(),"
                        "expires_at=clock_timestamp()+make_interval(secs=>:ttl) "
                        "WHERE project_id=:project AND id=:id"
                    ),
                    {"project": project, "id": job, "ttl": JOB_TTL_SECONDS},
                )
                self._event(
                    connection,
                    project,
                    job,
                    "retried",
                    row["attempt"],
                    request=str(request),
                    previous_code=row["error_code"],
                )
            return self._views(connection, project, [job])[0]

    def workers(self) -> WorkerReport:
        with self._engine.connect() as connection:
            workers = connection.execute(
                text(
                    "SELECT w.id,w.classes,w.version,w.started_at,w.seen_at,w.draining,"
                    f"({_LIVE_WORKER}) AS live FROM background_workers w "
                    "WHERE w.stopped_at IS NULL ORDER BY w.started_at DESC LIMIT 50"
                )
            ).mappings()
            views = tuple(
                WorkerView.model_validate({**row, "classes": tuple(row["classes"])})
                for row in workers
            )
            classes = connection.execute(
                text(
                    "SELECT c.name,c.capacity,"
                    "count(*) FILTER (WHERE j.state='running') AS running,"
                    "count(*) FILTER (WHERE j.state='ready') AS ready,"
                    "(SELECT count(*) FROM background_workers w WHERE c.name=ANY(w.classes) "
                    f"AND {_LIVE_WORKER}) AS live_workers "
                    "FROM job_classes c LEFT JOIN background_jobs j ON j.class=c.name "
                    "AND j.state IN ('running','ready') GROUP BY c.name,c.capacity ORDER BY c.name"
                )
            ).mappings()
            return WorkerReport(
                workers=views,
                classes=tuple(ClassView.model_validate(dict(row)) for row in classes),
            )

    # ------------------------------------------------------------------ worker port

    def register(
        self, worker: UUID, classes: frozenset[JobClass], version: str, structural_capacity: int
    ) -> dict[JobClass, int]:
        with self._engine.begin() as connection:
            connection.execute(
                text("UPDATE job_classes SET capacity=:capacity WHERE name='structural'"),
                {"capacity": structural_capacity},
            )
            connection.execute(
                text(
                    "INSERT INTO background_workers (id,classes,version) "
                    "VALUES (:id,:classes,:version)"
                ),
                {"id": worker, "classes": sorted(classes), "version": version},
            )
            rows = connection.execute(
                text("SELECT name,capacity FROM job_classes WHERE name=ANY(:names)"),
                {"names": sorted(classes)},
            )
            return {row.name: row.capacity for row in rows}

    def seen(self, worker: UUID, *, draining: bool = False, stopped: bool = False) -> None:
        with self._engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE background_workers SET seen_at=clock_timestamp(),draining=:draining,"
                    "stopped_at=CASE WHEN :stopped THEN clock_timestamp() END WHERE id=:id"
                ),
                {"id": worker, "draining": draining, "stopped": stopped},
            )

    def claim(self, worker: UUID, job_class: JobClass, ttl: float) -> Claim | None:
        """Locking the class row serializes claims of one class, which makes its cap exact."""
        with self._engine.begin() as connection:
            capacity = connection.execute(
                text("SELECT capacity FROM job_classes WHERE name=:name FOR NO KEY UPDATE"),
                {"name": job_class},
            ).scalar_one()
            running = connection.execute(
                text("SELECT count(*) FROM background_jobs WHERE class=:name AND state='running'"),
                {"name": job_class},
            ).scalar_one()
            if running >= capacity:
                return None
            row = (
                connection.execute(
                    text(
                        "UPDATE background_jobs j SET state='running',fence=j.fence+1,"
                        "attempt=j.attempt+1,worker_id=:worker,error_code=NULL,"
                        "started_at=coalesce(j.started_at,clock_timestamp()),"
                        "lease_until=clock_timestamp()+make_interval(secs=>:ttl) "
                        "FROM (SELECT project_id,id FROM background_jobs "
                        "WHERE class=:name AND state='ready' AND run_at<=clock_timestamp() "
                        "AND expires_at>clock_timestamp() ORDER BY priority,run_at,seq LIMIT 1 "
                        "FOR UPDATE SKIP LOCKED) p "
                        "WHERE j.project_id=p.project_id AND j.id=p.id RETURNING j.*"
                    ),
                    {"name": job_class, "worker": worker, "ttl": ttl},
                )
                .mappings()
                .first()
            )
            if row is None:
                return None
            self._event(
                connection,
                row["project_id"],
                row["id"],
                "claimed",
                row["attempt"],
                worker=str(worker),
            )
            return Claim(
                project_id=row["project_id"],
                id=row["id"],
                kind=row["kind"],
                job_class=row["class"],
                contract=row["contract"],
                payload=row["payload"],
                worker=worker,
                fence=row["fence"],
                attempt=row["attempt"],
                max_attempts=row["max_attempts"],
            )

    def heartbeat(self, claim: Claim, ttl: float) -> Heartbeat:
        with self._engine.begin() as connection:
            cancelled = connection.execute(
                text(
                    "UPDATE background_jobs SET "
                    "lease_until=clock_timestamp()+make_interval(secs=>:ttl) "
                    f"WHERE {_OWNED} RETURNING cancel_requested"
                ),
                {**_owner(claim), "ttl": ttl},
            ).scalar_one_or_none()
        return "lost" if cancelled is None else "cancel_requested" if cancelled else "live"

    def progress(self, claim: Claim, stage: str, step: str) -> None:
        with self._engine.begin() as connection:
            owned = connection.execute(
                text(f"SELECT 1 FROM background_jobs WHERE {_OWNED} FOR NO KEY UPDATE"),
                _owner(claim),
            ).first()
            if owned is None:
                raise JobLeaseLostError("The job lease was lost.")
            self._event(
                connection,
                claim.project_id,
                claim.id,
                "progress",
                claim.attempt,
                stage=stage,
                step=step,
            )

    def parents(self, claim: Claim) -> tuple[tuple[UUID, JobResult], ...]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT p.id,p.result FROM background_job_dependencies d "
                    "JOIN background_jobs p ON p.project_id=d.project_id AND p.id=d.parent "
                    "WHERE d.project_id=:project AND d.child=:id AND p.state='succeeded' "
                    "ORDER BY p.seq"
                ),
                {"project": claim.project_id, "id": claim.id},
            )
            return tuple((row.id, JobResult.model_validate(row.result)) for row in rows)

    def settle(self, claim: Claim, outcome: Settlement) -> None:
        with self._engine.begin() as connection:
            self._serialize(connection, claim.project_id)
            row = (
                connection.execute(
                    text(f"SELECT * FROM background_jobs WHERE {_OWNED} FOR UPDATE"), _owner(claim)
                )
                .mappings()
                .first()
            )
            if row is None:
                raise JobLeaseLostError("The job lease was lost.")
            project, job = claim.project_id, claim.id
            if outcome.kind == "succeeded":
                # A cancellation that arrived after the last commit cannot undo finished work.
                self._finish(connection, project, job, "succeeded", None, outcome.result)
            elif outcome.kind == "cancelled" or row["cancel_requested"]:
                self._finish(connection, project, job, "cancelled", "CANCELLED")
            elif outcome.kind == "busy":
                self._reschedule(connection, row, outcome.code or "BUSY", busy=True)
            elif outcome.kind == "retry" and row["attempt"] < row["max_attempts"]:
                self._reschedule(connection, row, outcome.code or "RETRY", busy=False)
            else:
                self._finish(connection, project, job, "dead", outcome.code)

    def reap(self, limit: int = 100) -> int:
        """Settle attempts whose lease ran out and unclaimed jobs that are too old to start."""
        stale = (
            "((state='running' AND lease_until<=clock_timestamp()) "
            "OR (state='ready' AND expires_at<=clock_timestamp()))"
        )
        with self._engine.connect() as connection:
            candidates = connection.execute(
                text(
                    f"SELECT project_id,id FROM background_jobs WHERE {stale} "
                    "ORDER BY project_id,seq LIMIT :limit"
                ),
                {"limit": limit},
            ).all()
        settled = 0
        for candidate in candidates:
            with self._engine.begin() as connection:
                self._serialize(connection, candidate.project_id)
                row = (
                    connection.execute(
                        text(
                            f"SELECT * FROM background_jobs WHERE {stale} "
                            "AND project_id=:project AND id=:id FOR UPDATE SKIP LOCKED"
                        ),
                        {"project": candidate.project_id, "id": candidate.id},
                    )
                    .mappings()
                    .first()
                )
                if row is None:
                    continue
                settled += 1
                project, job = row["project_id"], row["id"]
                if row["state"] == "ready":
                    self._finish(connection, project, job, "dead", "JOB_EXPIRED")
                elif row["cancel_requested"]:
                    self._finish(connection, project, job, "cancelled", "CANCELLED")
                elif row["kind"] in UNREPEATABLE:
                    self._finish(connection, project, job, "dead", "OUTCOME_UNKNOWN")
                elif row["attempt"] >= row["max_attempts"]:
                    self._finish(connection, project, job, "dead", "JOB_LEASE_EXPIRED")
                else:
                    self._reschedule(connection, row, "JOB_LEASE_EXPIRED", busy=False)
        return settled

    def runnable(self, classes: frozenset[JobClass]) -> int:
        with self._engine.connect() as connection:
            return int(
                connection.execute(
                    text(
                        "SELECT count(*) FROM background_jobs WHERE state='ready' "
                        "AND class=ANY(:classes) AND run_at<=clock_timestamp() "
                        "AND expires_at>clock_timestamp()"
                    ),
                    {"classes": sorted(classes)},
                ).scalar_one()
            )


def _json(value: dict[str, Any]) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def _owner(claim: Claim) -> dict[str, Any]:
    return {
        "project": claim.project_id,
        "id": claim.id,
        "worker": claim.worker,
        "fence": claim.fence,
    }


class PublicationGuard:
    """Remembers why a guarded commit was refused, because services may wrap the exception."""

    def __init__(self, claim: Claim) -> None:
        self.claim = claim
        self.refused: Heartbeat | None = None

    def check(self, session: Session) -> None:
        row = session.execute(
            text(f"SELECT cancel_requested FROM background_jobs WHERE {_OWNED} FOR SHARE"),
            _owner(self.claim),
        ).first()
        if row is None:
            self.refused = "lost"
            raise JobLeaseLostError("The job lease was lost before commit.")
        if row.cancel_requested:
            self.refused = "cancel_requested"
            raise JobCancelledError("The job was cancelled before commit.")


def guarded_session_factory(engine: Engine, guard: PublicationGuard) -> sessionmaker[Session]:
    """A session factory whose every commit first proves, in the same transaction, that this
    attempt still holds the lease and fence. The shared row lock keeps that true until the commit
    ends. It covers database commits only: files and processes keep their own fences."""

    class Guarded(Session):
        pass

    def before_commit(session: Session) -> None:
        session.flush()
        guard.check(session)

    event.listen(Guarded, "before_commit", before_commit)
    return sessionmaker(bind=engine, class_=Guarded, autoflush=False, expire_on_commit=False)
