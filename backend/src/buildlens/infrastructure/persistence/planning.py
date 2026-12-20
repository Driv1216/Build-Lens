"""PostgreSQL checkpoints. Work happens outside the fenced transactions."""

from time import time
from typing import Any, cast
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from buildlens.application.outbound_gate import canonical_json
from buildlens.application.plan_state import Change, PlanState
from buildlens.application.tools import Scope, ToolError, screen_data, screen_output
from buildlens.domain.planning import Revision
from buildlens.domain.source import digest
from buildlens.domain.tools import Json
from buildlens.infrastructure.persistence.models import (
    EngineeringApprovalRecord,
    EngineeringPlanRecord,
    EngineeringRevisionRecord,
    ProjectRecord,
)
from buildlens.infrastructure.persistence.tool_inventory import current_authority


def _configure(session: Session) -> None:
    session.execute(text("SET LOCAL statement_timeout = '3000ms'"))
    session.execute(text("SET LOCAL lock_timeout = '500ms'"))


def _verify(session: Session, scope: Scope, expected: Json) -> None:
    if "rules" in expected:
        session.scalar(
            select(ProjectRecord.id)
            .where(ProjectRecord.id == scope.project)
            .with_for_update(read=True)
        )
    actual = current_authority(session, scope, lock=True)
    if any(actual.get(key) != value for key, value in expected.items()):
        raise ToolError("PLAN_AUTHORITY_CHANGED", "conflict")


class SqlAlchemyPlans:
    def __init__(self, sessions: sessionmaker[Session], state_limit: int = 1024 * 1024) -> None:
        self.sessions = sessions
        self.state_limit = state_limit

    def _state_payload(self, state: PlanState) -> dict[str, Any]:
        encoded = state.model_dump_json()
        screen_data(encoded)
        if len(encoded.encode()) > self.state_limit:
            raise ToolError("PLAN_CHECKPOINT_LIMIT")
        value = cast(dict[str, Any], state.model_dump(mode="json"))
        screen_output(value)
        return value

    def create(self, state: PlanState) -> PlanState:
        with self.sessions.begin() as session:
            _configure(session)
            current_authority(session, Scope(state.project, state.intent.snapshot_id, "plan"))
            session.execute(
                insert(EngineeringPlanRecord)
                .values(
                    project_id=state.project,
                    id=state.id,
                    state=self._state_payload(state),
                )
                .on_conflict_do_nothing()
            )
            current = self._row(session, state.project, state.id)
            existing = cast(PlanState, PlanState.model_validate(current.state))
            if existing.input_digest != state.input_digest:
                raise ToolError("PLAN_IDEMPOTENCY_CONFLICT", "conflict")
            if existing.intent.snapshot_id != state.intent.snapshot_id and existing.generation == (
                state.id
            ):
                raise ToolError("PLAN_IDEMPOTENCY_CONFLICT", "conflict")
            return existing

    @staticmethod
    def _row(
        session: Session, project: UUID, plan: UUID, *, lock: bool = False
    ) -> EngineeringPlanRecord:
        query = select(EngineeringPlanRecord).where(
            EngineeringPlanRecord.project_id == project,
            EngineeringPlanRecord.id == plan,
        )
        row = session.scalar(query.with_for_update() if lock else query)
        if row is None:
            raise ToolError("PLAN_NOT_FOUND")
        return cast(EngineeringPlanRecord, row)

    def get(self, project: UUID, plan: UUID) -> PlanState:
        with self.sessions() as session:
            _configure(session)
            return cast(
                PlanState, PlanState.model_validate(self._row(session, project, plan).state)
            )

    def list_plans(self, project: UUID, limit: int, offset: int) -> list[Json]:
        with self.sessions() as session:
            _configure(session)
            if session.get(ProjectRecord, project) is None:
                raise ToolError("PROJECT_NOT_FOUND")
            state = EngineeringPlanRecord.state
            rows = session.execute(
                select(
                    EngineeringPlanRecord.id,
                    state["intent"]["objective"].as_string().label("objective"),
                    state["intent"]["snapshot_id"].as_string().label("snapshot_id"),
                    state["status"].as_string().label("status"),
                    state["parent"].as_string().label("parent"),
                    state["expires_at"].as_float().label("expires_at"),
                )
                .where(EngineeringPlanRecord.project_id == project)
                .order_by(EngineeringPlanRecord.created_at.desc(), EngineeringPlanRecord.id)
                .limit(limit)
                .offset(offset)
            )
            now = time()
            return [
                {
                    "id": str(row.id),
                    "objective": row.objective,
                    "snapshot_id": row.snapshot_id,
                    "status": "expired"
                    if row.expires_at <= now
                    and row.status
                    not in {
                        "published",
                        "cancelled",
                        "stale",
                    }
                    else row.status,
                    "parent": row.parent,
                }
                for row in rows
            ]

    def change(
        self,
        project: UUID,
        plan: UUID,
        change: Change,
        *,
        verify_authority: bool = False,
        revision: Revision | None = None,
    ) -> PlanState:
        with self.sessions.begin() as session:
            _configure(session)
            row = self._row(session, project, plan, lock=True)
            old = PlanState.model_validate(row.state)
            new = change(old)
            if new.project != project or new.id != plan:
                raise ToolError("PLAN_SCOPE_CHANGED", "conflict")
            if verify_authority or old.intent.snapshot_id != new.intent.snapshot_id:
                _verify(session, Scope(project, new.intent.snapshot_id, "plan"), new.authority)
            if revision is not None:
                payload = revision.model_dump(mode="json")
                session.add(
                    EngineeringRevisionRecord(
                        project_id=project,
                        plan_id=plan,
                        id=revision.id,
                        snapshot_id=revision.intent.snapshot_id,
                        payload_digest=digest(payload),
                        payload=payload,
                    )
                )
            row.state = self._state_payload(new)
            return new

    def revisions(self, project: UUID, plan: UUID, limit: int, offset: int) -> list[Json]:
        with self.sessions() as session:
            _configure(session)
            self._row(session, project, plan)
            rows = session.execute(
                select(
                    EngineeringRevisionRecord.id,
                    EngineeringRevisionRecord.payload_digest,
                    EngineeringRevisionRecord.snapshot_id,
                    EngineeringRevisionRecord.created_at,
                )
                .where(
                    EngineeringRevisionRecord.project_id == project,
                    EngineeringRevisionRecord.plan_id == plan,
                )
                .order_by(EngineeringRevisionRecord.created_at.desc(), EngineeringRevisionRecord.id)
                .limit(limit)
                .offset(offset)
            )
            return [
                {
                    "id": str(row.id),
                    "digest": row.payload_digest,
                    "snapshot_id": str(row.snapshot_id),
                    "created_at": row.created_at.isoformat(),
                }
                for row in rows
            ]

    def revision(self, project: UUID, plan: UUID, revision: UUID) -> tuple[Revision, str, bool]:
        with self.sessions() as session:
            _configure(session)
            row = session.get(EngineeringRevisionRecord, (project, plan, revision))
            if row is None:
                raise ToolError("REVISION_NOT_FOUND")
            if digest(row.payload) != row.payload_digest:
                raise ToolError("PLAN_REVISION_INTEGRITY_FAILED", "integrity_failed")
            approved = session.get(EngineeringApprovalRecord, (project, plan, revision))
            return (
                Revision.model_validate(row.payload),
                row.payload_digest,
                bool(approved and approved.revision_digest == row.payload_digest),
            )

    def approve(self, project: UUID, plan: UUID, revision: UUID, digest_: str) -> None:
        raise ToolError("NAMED_STRATEGY_APPROVAL_REQUIRED", "denied")

    def canonical_revision(self, project: UUID, plan: UUID, revision: UUID) -> bytes:
        with self.sessions() as session:
            _configure(session)
            row = session.get(EngineeringRevisionRecord, (project, plan, revision))
            if row is None:
                raise ToolError("REVISION_NOT_FOUND")
            if digest(row.payload) != row.payload_digest:
                raise ToolError("PLAN_REVISION_INTEGRITY_FAILED", "integrity_failed")
            screen_output(row.payload)
            return canonical_json(row.payload)
