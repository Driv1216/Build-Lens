"""Candidate facts are content addressed and never published as project observations."""

from typing import Any, cast
from uuid import UUID

from sqlalchemy import Column, ForeignKeyConstraint, String, Table, Uuid, select
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.orm import Session, sessionmaker

from buildlens.application.tools import ToolError
from buildlens.domain.build_intelligence import CandidateFacts
from buildlens.domain.source import digest
from buildlens.infrastructure.persistence.builds import RUNS, SqlAlchemyBuilds
from buildlens.infrastructure.persistence.models import Base
from buildlens.infrastructure.persistence.planning import _configure

FACTS = Table(
    "build_candidate_facts",
    Base.metadata,
    Column("project_id", Uuid(), primary_key=True),
    Column("run_id", Uuid(), primary_key=True),
    Column("contract", String(64), primary_key=True),
    Column("path", String(1024), primary_key=True),
    Column("blob", String(64), primary_key=True),
    Column("payload", JSONB(), nullable=False),
    Column("payload_digest", String(64), nullable=False),
    ForeignKeyConstraint(["project_id", "run_id"], ["build_runs.project_id", "build_runs.id"]),
)


class SqlAlchemyCandidateFacts:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    def get(
        self, project: UUID, run: UUID, contract: str, path: str, blob: str
    ) -> CandidateFacts | None:
        with self.sessions.begin() as session:
            _configure(session)
            row = (
                session.execute(
                    select(FACTS).where(
                        FACTS.c.project_id == project,
                        FACTS.c.run_id == run,
                        FACTS.c.contract == contract,
                        FACTS.c.path == path,
                        FACTS.c.blob == blob,
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                return None
            if digest(row["payload"]) != row["payload_digest"]:
                raise ToolError("BUILD_CANDIDATE_FACTS_INTEGRITY_FAILED", "integrity_failed")
            facts: CandidateFacts = CandidateFacts.model_validate(row["payload"])
            if (facts.contract, facts.path, facts.blob) != (contract, path, blob):
                raise ToolError("BUILD_CANDIDATE_FACTS_IDENTITY_FAILED", "integrity_failed")
            return facts

    def retain(self, project: UUID, run: UUID, checkpoint: str, facts: CandidateFacts) -> None:
        if len(facts.model_dump_json().encode()) > 512 * 1024:
            raise ToolError("BUILD_CANDIDATE_FACTS_SIZE_LIMIT", "invalid")
        payload = cast(dict[str, Any], facts.model_dump(mode="json"))
        with self.sessions.begin() as session:
            _configure(session)
            row = (
                session.execute(
                    select(RUNS)
                    .where(
                        RUNS.c.project_id == project,
                        RUNS.c.id == run,
                    )
                    .with_for_update()
                )
                .mappings()
                .first()
            )
            if row is None:
                raise ToolError("BUILD_NOT_FOUND")
            state = SqlAlchemyBuilds._decode(row["state"], row["state_digest"])
            if state.checkpoint != checkpoint or state.status in {"cancelled", "recovery_required"}:
                raise ToolError("BUILD_CHECKPOINT_CHANGED", "conflict")
            session.execute(
                insert(FACTS)
                .values(
                    project_id=project,
                    run_id=run,
                    contract=facts.contract,
                    path=facts.path,
                    blob=facts.blob,
                    payload=payload,
                    payload_digest=digest(payload),
                )
                .on_conflict_do_nothing()
            )
            retained = session.scalar(
                select(FACTS.c.payload_digest).where(
                    FACTS.c.project_id == project,
                    FACTS.c.run_id == run,
                    FACTS.c.contract == facts.contract,
                    FACTS.c.path == facts.path,
                    FACTS.c.blob == facts.blob,
                )
            )
            if retained != digest(payload):
                raise ToolError("BUILD_CANDIDATE_FACTS_NONDETERMINISTIC", "integrity_failed")
