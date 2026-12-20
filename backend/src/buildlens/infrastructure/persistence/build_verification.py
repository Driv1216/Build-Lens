"""Verification publication locks both candidate authority and its session state."""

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
    Uuid,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.orm import Session, sessionmaker

from buildlens.application.tools import ToolError
from buildlens.domain.build_verification import ExecutionReceipt
from buildlens.domain.build_verification_session import VerificationSession
from buildlens.domain.source import digest
from buildlens.infrastructure.persistence.builds import RUNS, SqlAlchemyBuilds
from buildlens.infrastructure.persistence.models import (
    Base,
)
from buildlens.infrastructure.persistence.planning import _configure
from buildlens.infrastructure.persistence.strategy_gate import approved

SESSIONS = Table(
    "build_verifications",
    Base.metadata,
    Column("project_id", Uuid(), primary_key=True),
    Column("run_id", Uuid(), primary_key=True),
    Column("id", Uuid(), primary_key=True),
    Column("state", JSONB(), nullable=False),
    Column("state_digest", String(64), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("now()")),
    ForeignKeyConstraint(["project_id", "run_id"], ["build_runs.project_id", "build_runs.id"]),
)
EVENTS = Table(
    "build_verification_events",
    Base.metadata,
    Column("project_id", Uuid(), primary_key=True),
    Column("run_id", Uuid(), primary_key=True),
    Column("session_id", Uuid(), primary_key=True),
    Column("generation", BigInteger(), primary_key=True),
    Column("request_id", Uuid(), nullable=False),
    Column("command_digest", String(64), nullable=False),
    Column("state", JSONB(), nullable=False),
    Column("state_digest", String(64), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("now()")),
    ForeignKeyConstraint(
        ["project_id", "run_id", "session_id"],
        ["build_verifications.project_id", "build_verifications.run_id", "build_verifications.id"],
    ),
)
Index(
    "ix_build_verification_request",
    EVENTS.c.project_id,
    EVENTS.c.run_id,
    EVENTS.c.request_id,
    EVENTS.c.generation,
)
RECEIPTS = Table(
    "build_verification_receipts",
    Base.metadata,
    Column("project_id", Uuid(), primary_key=True),
    Column("run_id", Uuid(), primary_key=True),
    Column("id", Uuid(), primary_key=True),
    Column("session_id", Uuid(), nullable=False),
    Column("payload", JSONB(), nullable=False),
    Column("payload_digest", String(64), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("now()")),
    ForeignKeyConstraint(
        ["project_id", "run_id", "session_id"],
        ["build_verifications.project_id", "build_verifications.run_id", "build_verifications.id"],
    ),
)


class SqlAlchemyVerifications:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    def _build(self, session: Session, state: VerificationSession, settling: bool = False) -> None:
        row = (
            session.execute(
                select(RUNS)
                .where(
                    RUNS.c.project_id == state.project,
                    RUNS.c.id == state.run,
                )
                .with_for_update()
            )
            .mappings()
            .first()
        )
        if row is None:
            raise ToolError("BUILD_NOT_FOUND")
        build = SqlAlchemyBuilds._decode(row["state"], row["state_digest"])
        if (
            build.generation != state.build_generation
            or build.status != "ready_for_verification"
            or build.checkpoint != state.scope.checkpoint
            or state.project != state.scope.project
            or state.run != state.scope.run
        ):
            raise ToolError("VERIFICATION_BUILD_CHANGED", "conflict")
        if not settling:
            approved(session, build.grant)

    def create(self, state: VerificationSession) -> VerificationSession:
        with self.sessions.begin() as session:
            _configure(session)
            self._build(session, state)
            existing = (
                session.execute(
                    select(SESSIONS).where(
                        SESSIONS.c.project_id == state.project,
                        SESSIONS.c.run_id == state.run,
                        SESSIONS.c.id == state.id,
                    )
                )
                .mappings()
                .first()
            )
            if existing is not None:
                retained = self._decode(existing["state"], existing["state_digest"])
                if retained.approval_digest != state.approval_digest:
                    raise ToolError("VERIFICATION_IDEMPOTENCY_CONFLICT", "conflict")
                return retained
            session.execute(
                insert(SESSIONS).values(
                    project_id=state.project,
                    run_id=state.run,
                    id=state.id,
                    state=self._payload(state),
                    state_digest=state.fingerprint,
                )
            )
        return state

    def get(self, project: UUID, run: UUID, session_id: UUID) -> VerificationSession:
        with self.sessions.begin() as session:
            _configure(session)
            row = (
                session.execute(
                    select(SESSIONS).where(
                        SESSIONS.c.project_id == project,
                        SESSIONS.c.run_id == run,
                        SESSIONS.c.id == session_id,
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise ToolError("VERIFICATION_NOT_FOUND")
            return self._decode(row["state"], row["state_digest"])

    def compare_swap(
        self,
        before: VerificationSession,
        after: VerificationSession,
        request: UUID,
        command: str,
    ) -> VerificationSession:
        if (
            before.approval_digest != after.approval_digest
            or after.generation != before.generation + 1
        ):
            raise ToolError("VERIFICATION_SPECIFICATION_CHANGED", "conflict")
        with self.sessions.begin() as session:
            _configure(session)
            self._build(
                session, after, settling=before.status == "running" and after.status != "running"
            )
            commands = session.scalars(
                select(EVENTS.c.command_digest).where(
                    EVENTS.c.project_id == before.project,
                    EVENTS.c.run_id == before.run,
                    EVENTS.c.request_id == request,
                )
            ).all()
            if any(item != command for item in commands):
                raise ToolError("VERIFICATION_IDEMPOTENCY_CONFLICT", "conflict")
            row = (
                session.execute(
                    select(SESSIONS)
                    .where(
                        SESSIONS.c.project_id == before.project,
                        SESSIONS.c.run_id == before.run,
                        SESSIONS.c.id == before.id,
                    )
                    .with_for_update()
                )
                .mappings()
                .first()
            )
            if row is None or self._decode(row["state"], row["state_digest"]) != before:
                raise ToolError("VERIFICATION_GENERATION_CHANGED", "conflict")
            payload = self._payload(after)
            session.execute(
                SESSIONS.update()
                .where(
                    SESSIONS.c.project_id == before.project,
                    SESSIONS.c.run_id == before.run,
                    SESSIONS.c.id == before.id,
                )
                .values(state=payload, state_digest=after.fingerprint)
            )
            session.execute(
                insert(EVENTS).values(
                    project_id=before.project,
                    run_id=before.run,
                    session_id=before.id,
                    generation=after.generation,
                    request_id=request,
                    command_digest=command,
                    state=payload,
                    state_digest=after.fingerprint,
                )
            )
        return after

    def replay(
        self,
        project: UUID,
        run: UUID,
        request: UUID,
        command: str,
    ) -> VerificationSession | None:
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
                raise ToolError("VERIFICATION_IDEMPOTENCY_CONFLICT", "conflict")
            state = self._decode(row["state"], row["state_digest"])
            if state.status == "running":
                raise ToolError("VERIFICATION_PENDING_REQUIRES_RECOVERY", "conflict")
            return state

    def pending_operation(
        self,
        project: UUID,
        run: UUID,
        request: UUID,
        command: str,
    ) -> VerificationSession | None:
        """Native recovery inspection, including an operation whose acknowledgement was lost."""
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
                raise ToolError("VERIFICATION_IDEMPOTENCY_CONFLICT", "conflict")
            return self._decode(row["state"], row["state_digest"])

    def record_return(self, state: VerificationSession, receipt: ExecutionReceipt) -> None:
        if receipt.scope != state.scope:
            raise ToolError("VERIFICATION_RECEIPT_SCOPE_CHANGED", "integrity_failed")
        payload = cast(dict[str, Any], receipt.model_dump(mode="json"))
        fingerprint = digest(payload)
        with self.sessions.begin() as session:
            _configure(session)
            session.execute(
                insert(RECEIPTS)
                .values(
                    project_id=state.project,
                    run_id=state.run,
                    session_id=state.id,
                    id=receipt.id,
                    payload=payload,
                    payload_digest=fingerprint,
                )
                .on_conflict_do_nothing()
            )
            retained = session.scalar(
                select(RECEIPTS.c.payload_digest).where(
                    RECEIPTS.c.project_id == state.project,
                    RECEIPTS.c.run_id == state.run,
                    RECEIPTS.c.id == receipt.id,
                )
            )
            if retained != fingerprint:
                raise ToolError("VERIFICATION_RECEIPT_ID_CONFLICT", "integrity_failed")

    @staticmethod
    def _payload(state: VerificationSession) -> dict[str, Any]:
        if len(state.model_dump_json().encode()) > 1024 * 1024:
            raise ToolError("VERIFICATION_STATE_SIZE_LIMIT", "invalid")
        return cast(dict[str, Any], state.model_dump(mode="json"))

    @staticmethod
    def _decode(payload: Any, fingerprint: str) -> VerificationSession:
        if digest(payload) != fingerprint:
            raise ToolError("VERIFICATION_STATE_INTEGRITY_FAILED", "integrity_failed")
        result: VerificationSession = VerificationSession.model_validate(payload)
        return result
