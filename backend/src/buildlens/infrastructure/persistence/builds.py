"""PostgreSQL Build journal. Checkpoint objects are durable before CAS publication."""

from typing import Any, cast
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    ForeignKeyConstraint,
    Index,
    String,
    Table,
    UniqueConstraint,
    Uuid,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.orm import Session, sessionmaker

from buildlens.application.tools import ToolError
from buildlens.domain.build_run import BuildGrant, BuildRun
from buildlens.domain.planning import Revision
from buildlens.domain.source import digest
from buildlens.infrastructure.persistence.models import (
    Base,
    EngineeringRevisionRecord,
    ProjectRecord,
)
from buildlens.infrastructure.persistence.planning import _configure
from buildlens.infrastructure.persistence.strategy_gate import approved

RUNS = Table(
    "build_runs",
    Base.metadata,
    Column("project_id", Uuid(), primary_key=True),
    Column("id", Uuid(), primary_key=True),
    Column("plan_id", Uuid(), nullable=False),
    Column("revision_id", Uuid(), nullable=False),
    Column("generation", BigInteger(), nullable=False),
    Column("state", JSONB(), nullable=False),
    Column("state_digest", String(64), nullable=False),
    Column("status", String(40), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("now()")),
    ForeignKeyConstraint(
        ["project_id", "plan_id", "revision_id"],
        [
            "engineering_plan_revisions.project_id",
            "engineering_plan_revisions.plan_id",
            "engineering_plan_revisions.id",
        ],
    ),
)
Index(
    "uq_build_active_project",
    RUNS.c.project_id,
    unique=True,
    postgresql_where=RUNS.c.status != "cancelled",
)
EVENTS = Table(
    "build_events",
    Base.metadata,
    Column("project_id", Uuid(), primary_key=True),
    Column("run_id", Uuid(), primary_key=True),
    Column("generation", BigInteger(), primary_key=True),
    Column("request_id", Uuid(), nullable=False),
    Column("action", String(40), nullable=False),
    Column("command_digest", String(64), nullable=False),
    Column("state", JSONB(), nullable=False),
    Column("state_digest", String(64), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("now()")),
    ForeignKeyConstraint(["project_id", "run_id"], ["build_runs.project_id", "build_runs.id"]),
    UniqueConstraint(
        "project_id", "run_id", "request_id", "action", name="uq_build_event_request_action"
    ),
)
Index(
    "ix_build_event_request",
    EVENTS.c.project_id,
    EVENTS.c.run_id,
    EVENTS.c.request_id,
    EVENTS.c.generation,
)


class SqlAlchemyBuilds:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    def approved_revision(self, grant: BuildGrant) -> Revision:
        with self.sessions.begin() as session:
            _configure(session)
            return approved(session, grant)

    @staticmethod
    def _guard(session: Session, grant: BuildGrant) -> None:
        contract = session.scalar(
            select(EngineeringRevisionRecord.payload["contract"].astext).filter_by(
                project_id=grant.project, plan_id=grant.plan, id=grant.revision
            )
        )
        if grant.approval or contract == "plan.v2":
            approved(session, grant)

    def create(self, run: BuildRun) -> BuildRun:
        with self.sessions.begin() as session:
            _configure(session)
            session.scalar(
                select(ProjectRecord.id)
                .where(ProjectRecord.id == run.grant.project)
                .with_for_update()
            )
            self._guard(session, run.grant)
            existing = (
                session.execute(
                    select(RUNS).where(
                        RUNS.c.project_id == run.grant.project, RUNS.c.id == run.grant.run
                    )
                )
                .mappings()
                .first()
            )
            if existing is not None:
                state = self._decode(existing["state"], existing["state_digest"])
                if state.grant != run.grant:
                    raise ToolError("BUILD_IDEMPOTENCY_CONFLICT", "conflict")
                return state
            active = session.scalar(
                select(RUNS.c.id).where(
                    RUNS.c.project_id == run.grant.project, RUNS.c.status != "cancelled"
                )
            )
            if active is not None:
                raise ToolError("BUILD_PROJECT_BUSY", "busy")
            session.execute(
                insert(RUNS).values(
                    project_id=run.grant.project,
                    id=run.grant.run,
                    plan_id=run.grant.plan,
                    revision_id=run.grant.revision,
                    generation=run.generation,
                    state=self._payload(run),
                    state_digest=run.fingerprint,
                    status=run.status,
                )
            )
        return run

    def get(self, project: UUID, run: UUID) -> BuildRun:
        with self.sessions.begin() as session:
            _configure(session)
            row = (
                session.execute(select(RUNS).where(RUNS.c.project_id == project, RUNS.c.id == run))
                .mappings()
                .first()
            )
            if row is None:
                raise ToolError("BUILD_NOT_FOUND")
            return self._decode(row["state"], row["state_digest"])

    def latest_request(self, state: BuildRun) -> UUID | None:
        with self.sessions.begin() as session:
            _configure(session)
            result: UUID | None = session.scalar(
                select(EVENTS.c.request_id).where(
                    EVENTS.c.project_id == state.grant.project,
                    EVENTS.c.run_id == state.grant.run,
                    EVENTS.c.generation == state.generation,
                )
            )
            return result

    def compare_swap(
        self, before: BuildRun, after: BuildRun, request: UUID, action: str, command: str
    ) -> BuildRun:
        grant_before_budget = after.grant.model_copy(update={"budget": before.grant.budget})
        if (
            (after.grant != before.grant and action != "budget_extended")
            or grant_before_budget != before.grant
            or after.generation != before.generation + 1
        ):
            raise ToolError("BUILD_TRANSITION_INVALID", "invalid")
        with self.sessions.begin() as session:
            _configure(session)
            row = (
                session.execute(
                    select(RUNS)
                    .where(RUNS.c.project_id == before.grant.project, RUNS.c.id == before.grant.run)
                    .with_for_update()
                )
                .mappings()
                .first()
            )
            if row is None or self._decode(row["state"], row["state_digest"]) != before:
                raise ToolError("BUILD_GENERATION_CHANGED", "conflict")
            if action not in {
                "cancelled",
                "workspace_collected",
                "edit_recovered",
                "edit_failed",
                "agent_recovered",
                "agent_action_failed",
                "diagnostic_failed",
                "diagnostic_completed",
                "diagnostic_recovered",
                "verification_settled",
            }:
                self._guard(session, before.grant)
            session.execute(
                RUNS.update()
                .where(
                    RUNS.c.project_id == before.grant.project,
                    RUNS.c.id == before.grant.run,
                    RUNS.c.generation == before.generation,
                )
                .values(
                    generation=after.generation,
                    state=self._payload(after),
                    state_digest=after.fingerprint,
                    status=after.status,
                )
            )
            session.execute(
                insert(EVENTS).values(
                    project_id=before.grant.project,
                    run_id=before.grant.run,
                    generation=after.generation,
                    request_id=request,
                    action=action,
                    command_digest=command,
                    state=self._payload(after),
                    state_digest=after.fingerprint,
                )
            )
        return after

    def replay(self, project: UUID, run: UUID, request: UUID, command: str) -> BuildRun | None:
        with self.sessions.begin() as session:
            _configure(session)
            row = (
                session.execute(
                    select(EVENTS)
                    .where(
                        EVENTS.c.project_id == project,
                        EVENTS.c.run_id == run,
                        EVENTS.c.request_id == request,
                    )
                    .order_by(EVENTS.c.generation.desc())
                    .limit(1)
                )
                .mappings()
                .first()
            )
            if row is None:
                return None
            if row["command_digest"] != command:
                raise ToolError("BUILD_IDEMPOTENCY_CONFLICT", "conflict")
            if row["action"].startswith("agent_") and row["action"].endswith("_reserved"):
                raise ToolError("BUILD_PENDING_AGENT_REQUIRES_RECOVERY", "conflict")
            if row["action"] == "diagnostic_reserved":
                raise ToolError("BUILD_PENDING_DIAGNOSTIC_REQUIRES_RECOVERY", "conflict")
            if row["action"] == "diagnostic_failed":
                raise ToolError("BUILD_PREVIOUS_DIAGNOSTIC_FAILED", "conflict")
            if row["action"] == "edit_reserved":
                raise ToolError("BUILD_PENDING_EDIT_REQUIRES_RECOVERY", "conflict")
            if row["action"] == "edit_failed":
                raise ToolError("BUILD_PREVIOUS_EDIT_FAILED", "conflict")
            return self._decode(row["state"], row["state_digest"])

    def events(
        self, project: UUID, run: UUID, after: int = 0, limit: int = 25
    ) -> list[dict[str, Any]]:
        if after < 0 or not 1 <= limit <= 100:
            raise ToolError("BUILD_EVENT_PAGE_INVALID", "invalid")
        self.get(project, run)
        with self.sessions.begin() as session:
            _configure(session)
            rows = session.execute(
                select(
                    EVENTS.c.generation,
                    EVENTS.c.request_id,
                    EVENTS.c.action,
                    EVENTS.c.command_digest,
                    EVENTS.c.state_digest,
                    EVENTS.c.created_at,
                )
                .where(
                    EVENTS.c.project_id == project,
                    EVENTS.c.run_id == run,
                    EVENTS.c.generation > after,
                )
                .order_by(EVENTS.c.generation)
                .limit(limit)
            ).mappings()
            return [
                {
                    "generation": row["generation"],
                    "request_id": str(row["request_id"]),
                    "action": row["action"],
                    "command_digest": row["command_digest"],
                    "state_digest": row["state_digest"],
                    "created_at": row["created_at"].isoformat(),
                }
                for row in rows
            ]

    @staticmethod
    def _payload(run: BuildRun) -> dict[str, Any]:
        payload = cast(dict[str, Any], run.model_dump(mode="json"))
        if len(run.model_dump_json().encode()) > 1024 * 1024:
            raise ToolError("BUILD_STATE_SIZE_LIMIT", "invalid")
        return payload

    @staticmethod
    def _decode(payload: Any, expected: str) -> BuildRun:
        if digest(payload) != expected:
            raise ToolError("BUILD_STATE_INTEGRITY_FAILED", "integrity_failed")
        result: BuildRun = BuildRun.model_validate(payload)
        return result
