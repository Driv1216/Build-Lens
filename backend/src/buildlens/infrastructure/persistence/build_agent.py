"""Retain authenticated provider-return metadata even after publication is fenced."""

from uuid import UUID

from sqlalchemy import Column, DateTime, ForeignKeyConstraint, String, Table, Uuid, select, text
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.orm import Session, sessionmaker

from buildlens.application.outbound_gate import ProviderResult
from buildlens.application.tools import ToolError
from buildlens.domain.source import digest
from buildlens.infrastructure.persistence.models import Base
from buildlens.infrastructure.persistence.planning import _configure

RETURNS = Table(
    "build_agent_returns",
    Base.metadata,
    Column("project_id", Uuid(), primary_key=True),
    Column("run_id", Uuid(), primary_key=True),
    Column("attempt_id", Uuid(), primary_key=True),
    Column("payload", JSONB(), nullable=False),
    Column("payload_digest", String(64), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("now()")),
    ForeignKeyConstraint(["project_id", "run_id"], ["build_runs.project_id", "build_runs.id"]),
)


class SqlAlchemyAgentReturns:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    def retain(
        self, project: UUID, run: UUID, attempt: UUID, request: str, result: ProviderResult
    ) -> None:
        payload = {
            "request_digest": request,
            "response_digest": result.response_digest,
            "state": result.state,
            "reported_input_tokens": result.input_tokens,
            "reported_output_tokens": result.output_tokens,
        }
        fingerprint = digest(payload)
        with self.sessions.begin() as session:
            _configure(session)
            session.execute(
                insert(RETURNS)
                .values(
                    project_id=project,
                    run_id=run,
                    attempt_id=attempt,
                    payload=payload,
                    payload_digest=fingerprint,
                )
                .on_conflict_do_nothing()
            )
            retained = session.scalar(
                select(RETURNS.c.payload_digest).where(
                    RETURNS.c.project_id == project,
                    RETURNS.c.run_id == run,
                    RETURNS.c.attempt_id == attempt,
                )
            )
            if retained != fingerprint:
                raise ToolError("BUILD_AGENT_RETURN_ID_CONFLICT", "integrity_failed")
