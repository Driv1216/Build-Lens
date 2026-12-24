"""PostgreSQL store for Stage 34 routing. Every read verifies the retained fingerprint."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any, TypeVar, cast
from uuid import UUID, uuid4

from sqlalchemy import Table, func, insert, select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from buildlens.application.routing import StoredDecision
from buildlens.application.tools import ToolError
from buildlens.domain.routing import (
    Attestation,
    CatalogDraft,
    CatalogRevision,
    Contract,
    PolicyDraft,
    PolicyState,
    QualityEvidence,
    RouteDecision,
    RouteUsage,
    RoutingPolicy,
    TaskClass,
)
from buildlens.domain.source import digest
from buildlens.infrastructure.persistence.models import ProjectRecord
from buildlens.infrastructure.persistence.routing_schema import (
    ATTESTATIONS,
    CATALOGS,
    DECISIONS,
    EVIDENCE,
    POLICIES,
    USAGE,
)

_log = logging.getLogger(__name__)
_CATALOG_LOCK = 0x4247_4C52  # one catalog writer at a time in this database
C = TypeVar("C", bound=Contract)


def _read(row: Any, contract: type[C]) -> C:
    if digest(row.payload) != row.fingerprint:
        raise ToolError("ROUTING_RECORD_INTEGRITY", "integrity_failed")
    return cast(C, contract.model_validate(row.payload))


def _add(session: Session, table: Table, key: UUID, value: Contract, **columns: Any) -> None:
    payload = value.model_dump(mode="json")
    session.execute(
        insert(table).values(id=key, payload=payload, fingerprint=digest(payload), **columns)
    )


class SqlAlchemyRouting:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    # ------------------------------------------------------------- catalog

    @staticmethod
    def _latest(session: Session) -> Any:
        return session.execute(
            select(CATALOGS).order_by(CATALOGS.c.revision.desc()).limit(1)
        ).one_or_none()

    def catalog(self) -> CatalogRevision | None:
        with self.sessions() as session:
            row = self._latest(session)
            return _read(row, CatalogRevision) if row is not None else None

    def add_catalog(self, draft: CatalogDraft, author: str, expected: int) -> CatalogRevision:
        """Append a revision. ``expected`` is the revision the operator read (0 for none)."""
        with self.sessions.begin() as session:
            session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _CATALOG_LOCK})
            row = self._latest(session)
            current = row.revision if row is not None else 0
            if current != expected:
                raise ToolError("CATALOG_REVISION_CHANGED", "conflict")
            value = CatalogRevision(
                revision=current + 1, author=author, models=draft.models, ask=draft.ask
            )
            _add(
                session,
                CATALOGS,
                uuid4(),
                value,
                revision=value.revision,
                digest=value.digest,
                author=author,
            )
            return value

    # ------------------------------------------------------------- policies

    def policy(self, project: UUID, state: str = "active") -> RoutingPolicy | None:
        with self.sessions() as session:
            row = session.execute(
                select(POLICIES).where(POLICIES.c.project_id == project, POLICIES.c.state == state)
            ).one_or_none()
            return _read(row, RoutingPolicy) if row is not None else None

    def add_policy(
        self, project: UUID, draft: PolicyDraft, state: PolicyState, expected: int
    ) -> RoutingPolicy:
        """Append and activate (or shadow) a policy bound to the newest catalog revision."""
        with self.sessions.begin() as session:
            self._project(session, project, lock=True)
            catalog = self._latest(session)
            if catalog is None:
                raise ToolError("MODEL_CATALOG_REQUIRED", "conflict")
            keys = {spec.key for spec in _read(catalog, CatalogRevision).models}
            if any(set(rule.allowed) - keys for rule in draft.rules):
                raise ToolError("POLICY_MODEL_UNKNOWN", "invalid")
            current = (
                session.scalar(
                    select(func.max(POLICIES.c.revision)).where(POLICIES.c.project_id == project)
                )
                or 0
            )
            if current != expected:
                raise ToolError("POLICY_REVISION_CHANGED", "conflict")
            value = RoutingPolicy(
                revision=current + 1, catalog_digest=catalog.digest, rules=draft.rules
            )
            session.execute(
                update(POLICIES)
                .where(POLICIES.c.project_id == project, POLICIES.c.state == state)
                .values(state="superseded")
            )
            _add(
                session,
                POLICIES,
                uuid4(),
                value,
                project_id=project,
                revision=value.revision,
                catalog_id=catalog.id,
                digest=value.digest,
                state=state,
            )
            return value

    def stop_shadow(self, project: UUID) -> bool:
        with self.sessions.begin() as session:
            return (
                session.scalar(
                    update(POLICIES)
                    .where(POLICIES.c.project_id == project, POLICIES.c.state == "shadow")
                    .values(state="superseded")
                    .returning(POLICIES.c.id)
                )
                is not None
            )

    def policy_revision(self, project: UUID) -> int:
        with self.sessions() as session:
            self._project(session, project)
            return (
                session.scalar(
                    select(func.max(POLICIES.c.revision)).where(POLICIES.c.project_id == project)
                )
                or 0
            )

    @staticmethod
    def _project(session: Session, project: UUID, *, lock: bool = False) -> None:
        query = select(ProjectRecord.id).where(ProjectRecord.id == project)
        if session.scalar(query.with_for_update() if lock else query) is None:
            raise ToolError("PROJECT_NOT_FOUND")

    # ------------------------------------------------------------- attestations and evidence

    def attestations(self, catalog_digest: str) -> list[Attestation]:
        with self.sessions() as session:
            rows = session.execute(
                select(ATTESTATIONS)
                .join(CATALOGS, CATALOGS.c.id == ATTESTATIONS.c.catalog_id)
                .where(CATALOGS.c.digest == catalog_digest, ATTESTATIONS.c.revoked_at.is_(None))
                .order_by(ATTESTATIONS.c.created_at, ATTESTATIONS.c.id)
            )
            return [_read(row, Attestation) for row in rows]

    def attest(self, model_key: str, weights_digest: str, author: str) -> Attestation:
        """Record the operator's statement about the newest catalog's entry for this model."""
        with self.sessions.begin() as session:
            session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _CATALOG_LOCK})
            row = self._latest(session)
            spec = _read(row, CatalogRevision).spec(model_key) if row is not None else None
            if row is None or spec is None:
                raise ToolError("MODEL_NOT_FOUND")
            if spec.server is None:
                raise ToolError("MODEL_NOT_LOOPBACK", "invalid")
            if spec.weights_digest is None or spec.weights_digest != weights_digest:
                raise ToolError("WEIGHTS_DIGEST_MISMATCH", "conflict")
            value = Attestation(
                id=uuid4(),
                model_key=model_key,
                catalog_digest=row.digest,
                server=spec.server,
                weights_digest=weights_digest,
                cloud_features_disabled=True,
                attested_by=author,
                attested_at=datetime.now(UTC),
            )
            _add(
                session,
                ATTESTATIONS,
                value.id,
                value,
                model_key=model_key,
                catalog_id=row.id,
                weights_digest=weights_digest,
            )
            return value

    def revoke(self, attestation: UUID) -> None:
        with self.sessions.begin() as session:
            if (
                session.scalar(
                    update(ATTESTATIONS)
                    .where(ATTESTATIONS.c.id == attestation, ATTESTATIONS.c.revoked_at.is_(None))
                    .values(revoked_at=func.clock_timestamp())
                    .returning(ATTESTATIONS.c.id)
                )
                is None
            ):
                raise ToolError("ATTESTATION_NOT_FOUND")

    def evidence(self, project: UUID) -> list[QualityEvidence]:
        with self.sessions() as session:
            rows = session.execute(
                select(EVIDENCE)
                .where(EVIDENCE.c.project_id == project)
                .order_by(EVIDENCE.c.created_at, EVIDENCE.c.id)
            )
            return [_read(row, QualityEvidence) for row in rows]

    def add_evidence(self, project: UUID, value: QualityEvidence) -> QualityEvidence:
        with self.sessions.begin() as session:
            self._project(session, project, lock=True)
            existing = session.execute(
                select(EVIDENCE).where(
                    EVIDENCE.c.project_id == project, EVIDENCE.c.experiment_id == value.experiment
                )
            ).one_or_none()
            if existing is not None:
                return _read(existing, QualityEvidence)
            _add(
                session,
                EVIDENCE,
                value.id,
                value,
                project_id=project,
                model_key=value.model_key,
                task=value.task,
                contract_digest=value.contract_digest,
                experiment_id=value.experiment,
                status="qualified" if value.passes else "failed",
            )
            return value

    # ------------------------------------------------------------- decisions and usage

    def add_decision(
        self,
        project: UUID | None,
        key: UUID,
        decision: RouteDecision,
        *,
        subject: UUID | None = None,
        shadow_of: UUID | None = None,
    ) -> None:
        with self.sessions.begin() as session:
            if project is not None:
                self._project(session, project)
            _add(
                session,
                DECISIONS,
                key,
                decision,
                project_id=project,
                task=decision.request.task,
                selected=decision.selected,
                catalog_digest=decision.catalog_digest,
                policy_digest=decision.policy_digest,
                config_digest=decision.config_digest,
                subject=subject,
                shadow_of=shadow_of,
            )

    @staticmethod
    def _stored(session: Session, rows: list[Any]) -> list[StoredDecision]:
        usage: dict[UUID, list[RouteUsage]] = {row.id: [] for row in rows}
        if rows:
            for item in session.execute(
                select(USAGE)
                .where(USAGE.c.decision_id.in_(list(usage)))
                .order_by(USAGE.c.created_at, USAGE.c.id)
            ):
                usage[item.decision_id].append(_read(item, RouteUsage))
        return [
            StoredDecision(
                row.id,
                _read(row, RouteDecision),
                row.subject,
                row.shadow_of,
                row.created_at,
                tuple(usage[row.id]),
            )
            for row in rows
        ]

    def decision(self, project: UUID | None, key: UUID) -> StoredDecision | None:
        owner = (
            DECISIONS.c.project_id.is_(None)
            if project is None
            else (DECISIONS.c.project_id == project)
        )
        with self.sessions() as session:
            rows = session.execute(select(DECISIONS).where(DECISIONS.c.id == key, owner)).all()
            return next(iter(self._stored(session, list(rows))), None)

    def subject_decision(
        self, project: UUID, task: TaskClass, subject: UUID
    ) -> StoredDecision | None:
        with self.sessions() as session:
            rows = session.execute(
                select(DECISIONS)
                .where(
                    DECISIONS.c.project_id == project,
                    DECISIONS.c.task == task,
                    DECISIONS.c.subject == subject,
                    DECISIONS.c.shadow_of.is_(None),
                )
                .order_by(DECISIONS.c.created_at.desc(), DECISIONS.c.id)
                .limit(1)
            ).all()
            return next(iter(self._stored(session, list(rows))), None)

    def decisions(
        self,
        project: UUID,
        *,
        task: str | None = None,
        shadow: bool | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[StoredDecision]:
        query = select(DECISIONS).where(DECISIONS.c.project_id == project)
        if task is not None:
            query = query.where(DECISIONS.c.task == task)
        if shadow is not None:
            column = DECISIONS.c.shadow_of
            query = query.where(column.is_not(None) if shadow else column.is_(None))
        with self.sessions() as session:
            self._project(session, project)
            rows = session.execute(
                query.order_by(DECISIONS.c.created_at.desc(), DECISIONS.c.id)
                .limit(limit)
                .offset(offset)
            ).all()
            return self._stored(session, list(rows))

    def decisions_by_id(self, project: UUID, keys: list[UUID]) -> list[StoredDecision]:
        with self.sessions() as session:
            rows = session.execute(
                select(DECISIONS).where(DECISIONS.c.project_id == project, DECISIONS.c.id.in_(keys))
            ).all()
            return self._stored(session, list(rows))

    def add_usage(self, project: UUID | None, usage: RouteUsage) -> None:
        """Never raises for a database failure: the caller already holds a paid result, and its
        own attempt record stays authoritative. The gap is logged."""
        try:
            with self.sessions.begin() as session:
                _add(
                    session,
                    USAGE,
                    uuid4(),
                    usage,
                    decision_id=usage.decision,
                    outcome=usage.outcome,
                )
        except SQLAlchemyError as error:
            _log.warning("ROUTING_USAGE_NOT_RECORDED %s", type(error).__name__)
