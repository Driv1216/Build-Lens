"""Native workflow authority and effect journal, independent of LangGraph position."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4, uuid5

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKeyConstraint,
    Index,
    String,
    Table,
    Uuid,
    func,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session, sessionmaker

from buildlens.application.tools import ToolError
from buildlens.application.tracing import traced
from buildlens.domain.agent_runtime import Decision, Workflow, WorkflowSpec
from buildlens.domain.source import digest
from buildlens.infrastructure.persistence.models import Base

RUNS = Table(
    "runtime_workflows",
    Base.metadata,
    Column("project_id", Uuid(), primary_key=True),
    Column("id", Uuid(), primary_key=True),
    Column("thread_id", String(64), unique=True, nullable=False),
    Column("state", JSONB(), nullable=False),
    Column("state_digest", String(64), nullable=False),
    Column("created_request", Uuid(), nullable=False),
    Column("created_digest", String(64), nullable=False),
    Column("collected", Boolean(), nullable=False, server_default=text("false")),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    ForeignKeyConstraint(["project_id"], ["projects.id"]),
)
Index("uq_runtime_creation_request", RUNS.c.project_id, RUNS.c.created_request, unique=True)
INTENTS = Table(
    "runtime_intents",
    Base.metadata,
    Column("project_id", Uuid(), primary_key=True),
    Column("workflow_id", Uuid(), primary_key=True),
    Column("request_id", Uuid(), primary_key=True),
    Column("command_digest", String(64), nullable=False),
    Column("result", JSONB()),
    ForeignKeyConstraint(
        ["project_id", "workflow_id"], ["runtime_workflows.project_id", "runtime_workflows.id"]
    ),
)
EFFECTS = Table(
    "runtime_effects",
    Base.metadata,
    Column("project_id", Uuid(), primary_key=True),
    Column("workflow_id", Uuid(), primary_key=True),
    Column("id", Uuid(), primary_key=True),
    Column("step", BigInteger(), nullable=False),
    Column("driver", BigInteger(), nullable=False),
    Column("inputs", JSONB(), nullable=False),
    Column("input_digest", String(64), nullable=False),
    Column("status", String(32), nullable=False),
    Column("result", JSONB()),
    Column("result_digest", String(64)),
    ForeignKeyConstraint(
        ["project_id", "workflow_id"], ["runtime_workflows.project_id", "runtime_workflows.id"]
    ),
)
Index(
    "uq_runtime_effect_step",
    EFFECTS.c.project_id,
    EFFECTS.c.workflow_id,
    EFFECTS.c.step,
    unique=True,
)
DECISIONS = Table(
    "runtime_decisions",
    Base.metadata,
    Column("project_id", Uuid(), primary_key=True),
    Column("workflow_id", Uuid(), primary_key=True),
    Column("id", Uuid(), primary_key=True),
    Column("payload", JSONB(), nullable=False),
    Column("payload_digest", String(64), nullable=False),
    Column("consumed_by", Uuid()),
    ForeignKeyConstraint(
        ["project_id", "workflow_id"], ["runtime_workflows.project_id", "runtime_workflows.id"]
    ),
)
EVENTS = Table(
    "runtime_events",
    Base.metadata,
    Column("project_id", Uuid(), primary_key=True),
    Column("workflow_id", Uuid(), primary_key=True),
    Column("cursor", BigInteger(), primary_key=True),
    Column("payload", JSONB(), nullable=False),
    ForeignKeyConstraint(
        ["project_id", "workflow_id"], ["runtime_workflows.project_id", "runtime_workflows.id"]
    ),
)


def database_now(session: Session) -> datetime:
    """Decisions expire on the clock leases use, so a skewed application clock changes nothing."""
    return cast(datetime, session.scalar(select(func.clock_timestamp())))


def scope(table: Table, project: UUID, run: UUID) -> Any:
    key = table.c.id if table is RUNS else table.c.workflow_id
    return (table.c.project_id == project) & (key == run)


class WorkflowStore:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        *,
        installation_threads: int = 128,
        project_threads: int = 32,
    ) -> None:
        self.sessions = sessions
        self.installation_threads, self.project_threads = installation_threads, project_threads

    @staticmethod
    def _row(session: Session, project: UUID, run: UUID, lock: bool = False) -> Any:
        query = select(RUNS).where(scope(RUNS, project, run))
        row = session.execute(query.with_for_update() if lock else query).mappings().first()
        if row is None:
            raise ToolError("RUNTIME_NOT_FOUND", "unavailable")
        if digest(row["state"]) != row["state_digest"]:
            raise ToolError("RUNTIME_STATE_INTEGRITY", "integrity_failed")
        return row

    def get(self, project: UUID, run: UUID) -> Workflow:
        with self.sessions() as session:
            return cast(
                Workflow, Workflow.model_validate(self._row(session, project, run)["state"])
            )

    def thread(self, state: Workflow) -> str:
        with self.sessions() as session:
            return str(self._row(session, state.project, state.id)["thread_id"])

    def list_runs(self, project: UUID) -> list[Workflow]:
        with self.sessions() as session:
            rows = session.execute(
                select(RUNS)
                .where(RUNS.c.project_id == project)
                .order_by(RUNS.c.created_at.desc())
                .limit(128)
            ).mappings()
            return [
                Workflow.model_validate(self._row(session, project, r["id"])["state"]) for r in rows
            ]

    def create(self, project: UUID, spec: WorkflowSpec, request: UUID) -> Workflow:
        identity = digest(
            spec.model_dump(
                mode="json",
                exclude={key for key in ("repair", "exploration") if getattr(spec, key) is None},
            )
        )
        with self.sessions.begin() as session:
            session.execute(text("SELECT pg_advisory_xact_lock(724013881)"))
            prior = (
                session.execute(
                    select(RUNS).where(
                        RUNS.c.project_id == project, RUNS.c.created_request == request
                    )
                )
                .mappings()
                .first()
            )
            if prior is not None:
                if prior["created_digest"] != identity:
                    raise ToolError("RUNTIME_REQUEST_CONFLICT", "conflict")
                return cast(Workflow, Workflow.model_validate(prior["state"]))
            count = session.scalar(select(func.count()).select_from(RUNS).where(~RUNS.c.collected))
            own = session.scalar(
                select(func.count())
                .select_from(RUNS)
                .where(~RUNS.c.collected, RUNS.c.project_id == project)
            )
            if count >= self.installation_threads or own >= self.project_threads:
                raise ToolError("RUNTIME_THREAD_CAPACITY", "busy")
            state = Workflow(
                id=uuid4(),
                project=project,
                spec=spec,
                version="runtime.v3"
                if spec.exploration is not None
                else "runtime.v2"
                if spec.repair is not None
                else "runtime.v1",
            )
            payload = state.model_dump(mode="json")
            session.execute(
                RUNS.insert().values(
                    project_id=project,
                    id=state.id,
                    thread_id=uuid4().hex,
                    state=payload,
                    state_digest=digest(payload),
                    created_request=request,
                    created_digest=identity,
                )
            )
            return state

    def _write(
        self,
        session: Session,
        before: Workflow,
        *,
        event: dict[str, Any] | None = None,
        **changes: Any,
    ) -> Workflow:
        changes["cursor"] = before.cursor + 1
        after = before.model_copy(update=changes)
        payload = after.model_dump(mode="json")
        session.execute(
            update(RUNS)
            .where(scope(RUNS, before.project, before.id))
            .values(state=payload, state_digest=digest(payload), collected=after.collected)
        )
        session.execute(
            EVENTS.insert().values(
                project_id=before.project,
                workflow_id=before.id,
                cursor=after.cursor,
                payload={
                    "phase": after.phase,
                    "status": after.status,
                    "generation": after.generation,
                    "pending_ref": after.pending_ref,
                    **(event or {}),
                },
            )
        )
        return cast(Workflow, after)

    def progress(self, state: Workflow, result: dict[str, Any]) -> None:
        with self.sessions.begin() as session:
            current = Workflow.model_validate(
                self._row(session, state.project, state.id, True)["state"]
            )
            if current.driver != state.driver or current.status != "running":
                raise ToolError("RUNTIME_DRIVER_REVOKED", "cancelled")
            self._write(
                session,
                current,
                phase=result["phase"],
                event={
                    "evidence": dict(result.get("evidence", {})),
                    "findings": dict(result.get("findings", {})),
                },
            )

    def replay_intent(
        self, project: UUID, run: UUID, request: UUID, command: str
    ) -> Workflow | None:
        with self.sessions() as session:
            state = Workflow.model_validate(self._row(session, project, run)["state"])
            prior = (
                session.execute(
                    select(INTENTS).where(
                        scope(INTENTS, project, run),
                        INTENTS.c.request_id == request,
                    )
                )
                .mappings()
                .first()
            )
            if prior is None:
                return None
            if prior["command_digest"] != command:
                raise ToolError("RUNTIME_REQUEST_CONFLICT", "conflict")
            return cast(Workflow, state)

    def begin(
        self,
        project: UUID,
        run: UUID,
        generation: int,
        request: UUID,
        command: str,
        recover: bool = False,
    ) -> tuple[Workflow, bool]:
        with self.sessions.begin() as session:
            state = Workflow.model_validate(self._row(session, project, run, True)["state"])
            where = scope(INTENTS, project, run) & (INTENTS.c.request_id == request)
            prior = session.execute(select(INTENTS).where(where)).mappings().first()
            if prior is not None:
                if prior["command_digest"] != command:
                    raise ToolError("RUNTIME_REQUEST_CONFLICT", "conflict")
                return cast(Workflow, state), True
            allowed = {"ready", "paused"} | ({"running", "recovery_required"} if recover else set())
            if state.generation != generation or state.status not in allowed:
                raise ToolError("RUNTIME_GENERATION_OR_STATUS", "conflict")
            if state.collected:
                raise ToolError("RUNTIME_HISTORY_COLLECTED", "conflict")
            session.execute(
                INTENTS.insert().values(
                    project_id=project, workflow_id=run, request_id=request, command_digest=command
                )
            )
            return self._write(
                session,
                state,
                generation=state.generation + 1,
                driver=state.driver + 1,
                status="running",
                phase="driving",
            ), False

    def guard(self, state: Workflow) -> Workflow:
        current = self.get(state.project, state.id)
        if current.driver != state.driver or current.status != "running":
            raise ToolError("RUNTIME_DRIVER_REVOKED", "cancelled")
        return current

    def publish(self, state: Workflow, status: str, phase: str, pending: str = "") -> Workflow:
        with self.sessions.begin() as session:
            current = Workflow.model_validate(
                self._row(session, state.project, state.id, True)["state"]
            )
            if current.driver != state.driver or current.status != "running":
                return cast(Workflow, current)
            terminal = database_now(session) if status == "complete" else None
            return self._write(
                session,
                current,
                status=status,
                phase=phase,
                pending_ref=pending,
                terminal_at=terminal,
            )

    def cancel(self, project: UUID, run: UUID, generation: int, request: UUID) -> Workflow:
        command = digest(["cancel", generation])
        with self.sessions.begin() as session:
            current = Workflow.model_validate(self._row(session, project, run, True)["state"])
            prior = (
                session.execute(
                    select(INTENTS).where(
                        scope(INTENTS, project, run), INTENTS.c.request_id == request
                    )
                )
                .mappings()
                .first()
            )
            if prior:
                if prior["command_digest"] != command:
                    raise ToolError("RUNTIME_REQUEST_CONFLICT", "conflict")
                return cast(Workflow, current)
            if current.generation != generation or current.status in {"complete", "cancelled"}:
                raise ToolError("RUNTIME_GENERATION_OR_STATUS", "conflict")
            session.execute(
                INTENTS.insert().values(
                    project_id=project, workflow_id=run, request_id=request, command_digest=command
                )
            )
            return self._write(
                session,
                current,
                status="cancelled",
                phase="admission_closed",
                driver=current.driver + 1,
                generation=current.generation + 1,
                terminal_at=database_now(session),
            )

    def effect(self, state: Workflow, step: int) -> dict[str, Any] | None:
        identity = uuid5(state.id, f"effect:{step}")
        with self.sessions() as session:
            row = (
                session.execute(
                    select(EFFECTS).where(
                        scope(EFFECTS, state.project, state.id), EFFECTS.c.id == identity
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                return None
            if digest(row["inputs"]) != row["input_digest"] or (
                row["result"] is not None and digest(row["result"]) != row["result_digest"]
            ):
                raise ToolError("RUNTIME_EFFECT_INTEGRITY", "integrity_failed")
            return dict(row)

    @traced("runtime_journal.dispatch")
    def dispatch(
        self, state: Workflow, step: int, inputs: dict[str, Any], decision: UUID | None = None
    ) -> UUID:
        identity = uuid5(state.id, f"effect:{step}")
        with self.sessions.begin() as session:
            current = Workflow.model_validate(
                self._row(session, state.project, state.id, True)["state"]
            )
            if current.driver != state.driver or current.status != "running":
                raise ToolError("RUNTIME_DRIVER_REVOKED", "cancelled")
            # One transaction records the exact native operation before crossing its boundary.
            if decision is not None:
                row = (
                    session.execute(
                        select(DECISIONS)
                        .where(
                            scope(DECISIONS, state.project, state.id), DECISIONS.c.id == decision
                        )
                        .with_for_update()
                    )
                    .mappings()
                    .first()
                )
                if row is None or digest(row["payload"]) != row["payload_digest"]:
                    raise ToolError("RUNTIME_DECISION_UNKNOWN", "denied")
                granted = Decision.model_validate(row["payload"])
                if (
                    granted.pending_ref != inputs.get("pending_ref")
                    or granted.confirmation != inputs.get("confirmation")
                    or granted.expires_at <= database_now(session)
                    or row["consumed_by"]
                ):
                    raise ToolError("RUNTIME_DECISION_STALE", "denied")
                session.execute(
                    update(DECISIONS)
                    .where(scope(DECISIONS, state.project, state.id), DECISIONS.c.id == decision)
                    .values(consumed_by=identity)
                )
            session.execute(
                EFFECTS.insert().values(
                    project_id=state.project,
                    workflow_id=state.id,
                    id=identity,
                    step=step,
                    driver=state.driver,
                    inputs=inputs,
                    input_digest=digest(inputs),
                    status="dispatched",
                )
            )
        return identity

    @traced("runtime_journal.record")
    def record(self, state: Workflow, operation: UUID, result: dict[str, Any]) -> None:
        # Retain late native returns after cancellation.
        # These records confer no authority.
        with self.sessions.begin() as session:
            row = (
                session.execute(
                    select(EFFECTS)
                    .where(scope(EFFECTS, state.project, state.id), EFFECTS.c.id == operation)
                    .with_for_update()
                )
                .mappings()
                .one()
            )
            if row["result"] is not None and row["result_digest"] != digest(result):
                raise ToolError("RUNTIME_RESULT_CONFLICT", "conflict")
            session.execute(
                update(EFFECTS)
                .where(scope(EFFECTS, state.project, state.id), EFFECTS.c.id == operation)
                .values(result=result, result_digest=digest(result), status="complete")
            )

    def check_decision(self, state: Workflow, identity: UUID) -> Decision:
        with self.sessions() as session:
            row = (
                session.execute(
                    select(DECISIONS).where(
                        scope(DECISIONS, state.project, state.id),
                        DECISIONS.c.id == identity,
                    )
                )
                .mappings()
                .first()
            )
            if row is None or digest(row["payload"]) != row["payload_digest"]:
                raise ToolError("RUNTIME_DECISION_UNKNOWN", "denied")
            decision = Decision.model_validate(row["payload"])
            if (
                decision.pending_ref != state.pending_ref
                or row["consumed_by"]
                or decision.expires_at <= database_now(session)
            ):
                raise ToolError("RUNTIME_DECISION_STALE", "denied")
            return cast(Decision, decision)

    def decision(self, state: Workflow, identity: UUID) -> Decision:
        with self.sessions() as session:
            row = (
                session.execute(
                    select(DECISIONS).where(
                        scope(DECISIONS, state.project, state.id),
                        DECISIONS.c.id == identity,
                    )
                )
                .mappings()
                .first()
            )
            if row is None or digest(row["payload"]) != row["payload_digest"]:
                raise ToolError("RUNTIME_DECISION_UNKNOWN", "denied")
            return cast(Decision, Decision.model_validate(row["payload"]))

    def operations(self, state: Workflow) -> list[dict[str, Any]]:
        self.get(state.project, state.id)
        with self.sessions() as session:
            rows = session.execute(
                select(EFFECTS)
                .where(scope(EFFECTS, state.project, state.id))
                .order_by(EFFECTS.c.step)
                .limit(64)
            ).mappings()
            values = []
            for row in rows:
                if digest(row["inputs"]) != row["input_digest"] or (
                    row["result"] is not None and digest(row["result"]) != row["result_digest"]
                ):
                    raise ToolError("RUNTIME_EFFECT_INTEGRITY", "integrity_failed")
                values.append(dict(row))
            return values

    def journal(self, project: UUID, run: UUID) -> list[dict[str, Any]]:
        self.get(project, run)
        with self.sessions() as session:
            rows = session.execute(
                select(
                    EFFECTS.c.id,
                    EFFECTS.c.step,
                    EFFECTS.c.driver,
                    EFFECTS.c.status,
                    EFFECTS.c.input_digest,
                    EFFECTS.c.result_digest,
                )
                .where(scope(EFFECTS, project, run))
                .order_by(EFFECTS.c.step)
                .limit(64)
            ).mappings()
            return [dict(row) for row in rows]

    @traced("runtime_journal.decide")
    def decide(
        self, state: Workflow, request: UUID, generation: int, confirmation: str, review: str = ""
    ) -> Decision:
        with self.sessions.begin() as session:
            current = Workflow.model_validate(
                self._row(session, state.project, state.id, True)["state"]
            )
            row = (
                session.execute(
                    select(DECISIONS).where(
                        scope(DECISIONS, state.project, state.id), DECISIONS.c.id == request
                    )
                )
                .mappings()
                .first()
            )
            if row:
                decision = Decision.model_validate(row["payload"])
                if decision.confirmation != confirmation or decision.review != review:
                    raise ToolError("RUNTIME_REQUEST_CONFLICT", "conflict")
                return cast(Decision, decision)
            if (
                current.generation != generation
                or current.status != "paused"
                or not current.pending_ref
            ):
                raise ToolError("RUNTIME_DECISION_NOT_PENDING", "conflict")
            decision = Decision(
                id=request,
                project=state.project,
                workflow=state.id,
                pending_ref=current.pending_ref,
                confirmation=confirmation,
                expires_at=database_now(session) + timedelta(minutes=10),
                review=review,
            )
            payload = decision.model_dump(mode="json")
            session.execute(
                DECISIONS.insert().values(
                    project_id=state.project,
                    workflow_id=state.id,
                    id=request,
                    payload=payload,
                    payload_digest=digest(payload),
                )
            )
            return decision

    def events(self, project: UUID, run: UUID, after: int) -> list[dict[str, Any]]:
        self.get(project, run)
        with self.sessions() as session:
            return [
                dict(row)
                for row in session.execute(
                    select(EVENTS.c.cursor, EVENTS.c.payload)
                    .where(scope(EVENTS, project, run), EVENTS.c.cursor > after)
                    .order_by(EVENTS.c.cursor)
                    .limit(256)
                ).mappings()
            ]

    def unsettled(self, state: Workflow) -> bool:
        with self.sessions() as session:
            return bool(
                session.scalar(
                    select(func.count())
                    .select_from(EFFECTS)
                    .where(scope(EFFECTS, state.project, state.id), EFFECTS.c.status != "complete")
                )
            )
