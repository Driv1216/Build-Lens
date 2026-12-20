"""Project-qualified snapshot inventory reads and tool receipts."""

from typing import cast
from uuid import UUID

from sqlalchemy import Select, func, or_, select, text
from sqlalchemy.orm import Session, sessionmaker

from buildlens.application.tool_policy import Decision
from buildlens.application.tool_sources import safe_locator
from buildlens.application.tools import Scope, ToolError
from buildlens.domain.entities import Artifact, ProjectVersion
from buildlens.domain.source import digest
from buildlens.domain.tools import Json, Receipt
from buildlens.infrastructure.persistence.models import (
    ArchitectureRuleSetRecord,
    ArtifactRecord,
    InvestigationLeaseRecord,
    InvestigationRecord,
    NativePolicyDecisionRecord,
    ProjectVersionRecord,
    ToolReceiptRecord,
)
from buildlens.infrastructure.persistence.snapshots import SqlAlchemySnapshotStore, _artifact

POINTERS = {
    "structure": "active_analysis_id",
    "processing": "active_processing_run_id",
    "embeddings": "active_embedding_run_id",
    "catalog": "active_semantic_catalog_run_id",
    "architecture": "active_architecture_run_id",
    "flow_evidence": "active_flow_evidence_run_id",
    "flow": "active_flow_run_id",
}


def current_authority(session: Session, scope: Scope, *, lock: bool = False) -> Json:
    query = select(ProjectVersionRecord).where(
        ProjectVersionRecord.id == scope.snapshot,
        ProjectVersionRecord.project_id == scope.project,
        ProjectVersionRecord.scan_completed_at.is_not(None),
    )
    row = session.scalar(query.with_for_update(read=True) if lock else query)
    if row is None:
        raise ToolError("SNAPSHOT_NOT_FOUND")
    values: Json = {
        "project": str(scope.project),
        "snapshot": str(scope.snapshot),
        "manifest": (row.content_manifest or {}).get("digest"),
        "policy": row.policy_version,
    }
    for key, pointer in POINTERS.items():
        value = getattr(row, pointer)
        values[key] = str(value) if value else None
    rules = session.scalar(
        select(ArchitectureRuleSetRecord.version)
        .where(ArchitectureRuleSetRecord.project_id == scope.project)
        .order_by(ArchitectureRuleSetRecord.version.desc())
        .limit(1)
    )
    values["rules"] = rules
    return values


class ToolInventory:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions
        self.snapshots = SqlAlchemySnapshotStore(sessions)

    def snapshot(self, scope: Scope) -> ProjectVersion:
        snapshot = self.snapshots.get_snapshot(scope.project, scope.snapshot)
        if snapshot is None:
            raise ToolError("SNAPSHOT_NOT_FOUND")
        return snapshot

    def authority(self, scope: Scope) -> Json:
        with self.sessions() as session:
            session.execute(text("SET LOCAL statement_timeout = '2500ms'"))
            return current_authority(session, scope)

    def files(
        self,
        scope: Scope,
        prefix: str,
        after: str,
        limit: int,
        *,
        fingerprint_status: str | None = None,
    ) -> list[Artifact]:
        with self.sessions() as session:
            session.execute(text("SET LOCAL statement_timeout = '2500ms'"))
            query = self._files(scope)
            if fingerprint_status:
                query = query.where(ArtifactRecord.fingerprint_status == fingerprint_status)
            if prefix:
                query = query.where(
                    or_(
                        ArtifactRecord.locator == prefix,
                        ArtifactRecord.locator.startswith(prefix + "/", autoescape=True),
                    )
                )
            if after:
                query = query.where(ArtifactRecord.locator.collate("C") > after)
            rows = session.scalars(query.order_by(ArtifactRecord.locator.collate("C")).limit(limit))
            return [_artifact(record) for record in rows]

    def file(self, scope: Scope, locator: str, artifact_id: UUID | None = None) -> Artifact:
        with self.sessions() as session:
            session.execute(text("SET LOCAL statement_timeout = '2500ms'"))
            query = self._files(scope)
            query = query.where(
                ArtifactRecord.id == artifact_id
                if artifact_id
                else ArtifactRecord.locator == locator
            )
            record = session.scalar(query.limit(1))
            if record is None:
                raise ToolError("ARTIFACT_NOT_ADMITTED")
            safe_locator(record.locator)
            return _artifact(record)

    @staticmethod
    def _files(scope: Scope) -> Select[tuple[ArtifactRecord]]:
        return (
            select(ArtifactRecord)
            .join(
                ProjectVersionRecord, ProjectVersionRecord.id == ArtifactRecord.project_version_id
            )
            .where(
                ProjectVersionRecord.project_id == scope.project,
                ProjectVersionRecord.id == scope.snapshot,
                ProjectVersionRecord.scan_completed_at.is_not(None),
                ArtifactRecord.kind == "file",
                ArtifactRecord.inventory_status == "included",
                ArtifactRecord.ignore_status != "ignored",
            )
        )

    def audit(self, decision: Decision) -> None:
        from uuid import uuid4

        with self.sessions.begin() as session:
            session.execute(text("SET LOCAL statement_timeout = '2500ms'"))
            if decision.allowed and decision.caller == "investigator":
                if decision.run is None or decision.fence is None or decision.checkpoint is None:
                    raise ToolError("INVESTIGATION_RUN_AUTHORITY_REQUIRED", "denied")
                lease = session.scalar(
                    select(InvestigationLeaseRecord)
                    .where(
                        InvestigationLeaseRecord.project_id == decision.project,
                        InvestigationLeaseRecord.run_id == decision.run,
                        InvestigationLeaseRecord.fence == decision.fence,
                        InvestigationLeaseRecord.expires_at > func.clock_timestamp(),
                    )
                    .with_for_update(read=True)
                )
                run = session.scalar(
                    select(InvestigationRecord)
                    .where(
                        InvestigationRecord.project_id == decision.project,
                        InvestigationRecord.id == decision.run,
                    )
                    .with_for_update(read=True)
                )
                if (
                    lease is None
                    or run is None
                    or run.state.get("checkpoint") != decision.checkpoint
                    or run.state.get("status") != "running"
                    or not run.state.get("outstanding")
                    or not decision.reservation_digest
                ):
                    raise ToolError("INVESTIGATION_ADMISSION_CLOSED", "denied")
            session.add(
                NativePolicyDecisionRecord(
                    project_id=decision.project, id=uuid4(), payload=decision.payload()
                )
            )

    def retain(self, receipt: Receipt) -> None:
        with self.sessions.begin() as session:
            session.execute(text("SET LOCAL statement_timeout = '2500ms'"))
            session.add(
                ToolReceiptRecord(
                    id=receipt.invocation_id,
                    project_id=receipt.project_id,
                    snapshot_id=receipt.snapshot_id,
                    payload=receipt.model_dump(mode="json"),
                )
            )

    def receipt(self, scope: Scope, invocation: UUID) -> Receipt:
        with self.sessions() as session:
            session.execute(text("SET LOCAL statement_timeout = '2500ms'"))
            row = session.get(ToolReceiptRecord, (scope.project, invocation))
            if row is None or row.snapshot_id != scope.snapshot:
                raise ToolError("RECEIPT_NOT_FOUND")
            value = cast(Receipt, Receipt.model_validate(row.payload))
            if (
                value.invocation_id != invocation
                or value.project_id != scope.project
                or value.snapshot_id != scope.snapshot
                or value.integrity_digest is not None
                and digest(value.model_dump(mode="json", exclude={"integrity_digest"}))
                != value.integrity_digest
            ):
                raise ToolError("TOOL_RECEIPT_INTEGRITY_FAILED", "integrity_failed")
            return value
