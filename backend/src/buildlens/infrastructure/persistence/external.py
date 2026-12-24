"""PostgreSQL store for Stage 35 governed integrations.

Short transactions with a statement timeout. ``FOR UPDATE`` is taken only around admission and
attempt state transitions and is never held across remote I/O (the service sends outside every
transaction). Each row's ``payload`` is the full immutable record and ``fingerprint`` its digest,
verified on every read. Uniqueness and partial unique indexes enforce one approval per preview,
one attempt per approval, one unresolved attempt per target and one stored result per request.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Literal, TypeVar, cast
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import Table, and_, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from buildlens.application.external_ports import Page
from buildlens.domain.external import (
    UNRESOLVED_STATES,
    AttemptState,
    CatalogEntry,
    CIExecutionProfile,
    ConnectionRecord,
    ExternalApproval,
    ExternalAttempt,
    ExternalAuditEvent,
    ExternalEffectResult,
    ExternalError,
    ExternalPreview,
    ExternalReadResult,
    Json,
    ReconciliationEvent,
    ReconciliationStatus,
    StoredResponse,
    digest,
)
from buildlens.infrastructure.persistence.external_schema import (
    APPROVALS,
    ATTEMPTS,
    AUDIT,
    CATALOG,
    CI_PROFILES,
    CONNECTIONS,
    OBSERVATIONS,
    PREVIEWS,
    RECONCILIATIONS,
    REQUESTS,
)

M = TypeVar("M", bound=BaseModel)
_TIMEOUT = text("SET LOCAL statement_timeout = '2500ms'")
_MAX_PAGE = 100


def fingerprint(payload: Json) -> str:
    return digest(payload, domain="external-row.v1")


def _payload(model: BaseModel) -> Json:
    return cast(Json, model.model_dump(mode="json"))


def _load(row: Any, model: type[M]) -> M:
    payload = row.payload
    if not isinstance(payload, dict) or fingerprint(payload) != row.fingerprint:
        raise ExternalError("stale_authority", "EXTERNAL_RECORD_INTEGRITY_FAILED")
    return cast(M, model.model_validate(payload))


def encode_cursor(kind: str, project: UUID, created: datetime, ident: UUID) -> str:
    data = json.dumps(
        [kind, digest(str(project), domain="cursor-scope")[:16], created.isoformat(), str(ident)]
    ).encode()
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def decode_cursor(kind: str, project: UUID, cursor: str) -> tuple[datetime, UUID]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        scope, owner, created, ident = json.loads(raw)
        if scope != kind or owner != digest(str(project), domain="cursor-scope")[:16]:
            raise ValueError("scope")
        return datetime.fromisoformat(created), UUID(ident)
    except (ValueError, TypeError):
        raise ExternalError("invalid", "EXTERNAL_CURSOR_INVALID") from None


class SqlAlchemyExternalStore:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self._sessions = sessions

    @contextmanager
    def _tx(self) -> Iterator[Session]:
        with self._sessions.begin() as session:
            session.execute(_TIMEOUT)
            yield session

    # ------------------------------------------------------------------ shared

    def _audit(self, session: Session, event: ExternalAuditEvent) -> None:
        payload = _payload(event)
        session.execute(
            insert(AUDIT).values(
                project_id=event.project,
                id=event.id,
                created_at=event.at,
                payload=payload,
                fingerprint=fingerprint(payload),
                action=event.action,
                decision=event.decision,
                subject_id=event.subject_id,
            )
        )

    def _page(
        self,
        table: Table,
        kind: str,
        project: UUID,
        cursor: str | None,
        limit: int,
        model: type[M],
        view: Callable[[M], Json] | None = None,
    ) -> Page:
        size = max(1, min(limit, _MAX_PAGE))
        query = select(table.c.id, table.c.created_at, table.c.payload, table.c.fingerprint).where(
            table.c.project_id == project
        )
        if cursor:
            created, ident = decode_cursor(kind, project, cursor)
            query = query.where(
                (table.c.created_at < created)
                | and_(table.c.created_at == created, table.c.id < ident)
            )
        query = query.order_by(table.c.created_at.desc(), table.c.id.desc()).limit(size + 1)
        with self._tx() as session:
            rows = session.execute(query).all()
        items: list[Json] = []
        for row in rows[:size]:
            record = _load(row, model)
            items.append(view(record) if view else _payload(record))
        last = rows[size - 1] if len(rows) > size else None
        return Page(
            items=tuple(items),
            cursor=encode_cursor(kind, project, last.created_at, last.id) if last else None,
        )

    # ---------------------------------------------------------- idempotency

    def stored_response(
        self, project: UUID, request_id: UUID, operation: str
    ) -> StoredResponse | None:
        with self._tx() as session:
            row = session.execute(
                select(REQUESTS.c.content_hash, REQUESTS.c.response).where(
                    REQUESTS.c.project_id == project,
                    REQUESTS.c.request_id == request_id,
                    REQUESTS.c.operation == operation,
                )
            ).first()
        if row is None:
            return None
        return StoredResponse(
            request_id=request_id,
            operation=operation,
            content_hash=row.content_hash,
            response=row.response,
        )

    def store_response(self, project: UUID, response: StoredResponse) -> StoredResponse:
        with self._tx() as session:
            session.execute(
                pg_insert(REQUESTS)
                .values(
                    project_id=project,
                    request_id=response.request_id,
                    operation=response.operation,
                    content_hash=response.content_hash,
                    response=response.response,
                )
                .on_conflict_do_nothing(index_elements=["project_id", "request_id", "operation"])
            )
        stored = self.stored_response(project, response.request_id, response.operation)
        if stored is None:
            raise ExternalError("unavailable", "EXTERNAL_REQUEST_STORE_FAILED")
        return stored

    # ---------------------------------------------------------------- audit

    def append_audit(self, event: ExternalAuditEvent) -> None:
        with self._tx() as session:
            self._audit(session, event)

    def list_audit(self, project: UUID, cursor: str | None, limit: int) -> Page:
        return self._page(AUDIT, "audit", project, cursor, limit, ExternalAuditEvent)

    # ---------------------------------------------------------- connections

    @staticmethod
    def _connection_values(record: ConnectionRecord) -> dict[str, object]:
        payload = _payload(record)
        return dict(
            payload=payload,
            fingerprint=fingerprint(payload),
            provider=record.provider,
            origin=record.origin,
            resource=record.resource,
            tenant=record.tenant,
            subject=record.subject,
            credential_ref=record.credential_ref.key if record.credential_ref else None,
            grant_generation=record.grant_generation,
            status=record.status,
            revision=record.revision,
            revoked_at=record.revoked_at,
        )

    def insert_connection(
        self, record: ConnectionRecord, audit: ExternalAuditEvent
    ) -> ConnectionRecord:
        try:
            with self._tx() as session:
                session.execute(
                    insert(CONNECTIONS).values(
                        project_id=record.project,
                        id=record.id,
                        created_at=record.created_at,
                        **self._connection_values(record),
                    )
                )
                self._audit(session, audit)
        except IntegrityError:
            raise ExternalError("revision_conflict", "EXTERNAL_CONNECTION_EXISTS") from None
        return record

    def connection(self, project: UUID, connection: UUID) -> ConnectionRecord:
        with self._tx() as session:
            row = session.execute(
                select(CONNECTIONS.c.payload, CONNECTIONS.c.fingerprint).where(
                    CONNECTIONS.c.project_id == project, CONNECTIONS.c.id == connection
                )
            ).first()
        if row is None:
            raise ExternalError("not_found", "EXTERNAL_CONNECTION_NOT_FOUND")
        record = _load(row, ConnectionRecord)
        if record.project != project or record.id != connection:
            raise ExternalError("stale_authority", "EXTERNAL_RECORD_INTEGRITY_FAILED")
        return record

    def list_connections(self, project: UUID, cursor: str | None, limit: int) -> Page:
        return self._page(CONNECTIONS, "connections", project, cursor, limit, ConnectionRecord)

    def update_connection(
        self, record: ConnectionRecord, expected_revision: int, audit: ExternalAuditEvent
    ) -> ConnectionRecord:
        if record.revision != expected_revision + 1:
            raise ExternalError("invalid", "EXTERNAL_REVISION_STEP_INVALID")
        try:
            with self._tx() as session:
                result = session.execute(
                    update(CONNECTIONS)
                    .where(
                        CONNECTIONS.c.project_id == record.project,
                        CONNECTIONS.c.id == record.id,
                        CONNECTIONS.c.revision == expected_revision,
                    )
                    .values(updated_at=text("now()"), **self._connection_values(record))
                )
                if result.rowcount != 1:
                    raise ExternalError("revision_conflict", "EXTERNAL_CONNECTION_REVISION_CHANGED")
                self._audit(session, audit)
        except IntegrityError:
            raise ExternalError("revision_conflict", "EXTERNAL_CONNECTION_EXISTS") from None
        return record

    # -------------------------------------------------------------- catalog

    def replace_catalog(
        self,
        project: UUID,
        connection: UUID,
        grant_generation: int,
        entries: Sequence[CatalogEntry],
        audit: ExternalAuditEvent,
    ) -> None:
        with self._tx() as session:
            session.execute(
                update(CATALOG)
                .where(
                    CATALOG.c.project_id == project,
                    CATALOG.c.connection == connection,
                    CATALOG.c.superseded_at.is_(None),
                )
                .values(superseded_at=text("now()"))
            )
            for entry in entries:
                if (
                    entry.project != project
                    or entry.connection != connection
                    or (entry.grant_generation != grant_generation)
                ):
                    raise ExternalError("invalid", "EXTERNAL_CATALOG_SCOPE_MISMATCH")
                payload = _payload(entry)
                session.execute(
                    insert(CATALOG).values(
                        project_id=project,
                        id=entry.id,
                        created_at=entry.observed_at,
                        payload=payload,
                        fingerprint=fingerprint(payload),
                        connection=connection,
                        grant_generation=grant_generation,
                        namespace=entry.namespace,
                        kind=entry.kind,
                        name=entry.name,
                        entry_digest=entry.entry_digest,
                        review_status=entry.review_status,
                        expires_at=entry.expires_at,
                    )
                )
            self._audit(session, audit)

    def catalog(self, project: UUID, connection: UUID, grant_generation: int) -> list[CatalogEntry]:
        with self._tx() as session:
            rows = session.execute(
                select(CATALOG.c.payload, CATALOG.c.fingerprint)
                .where(
                    CATALOG.c.project_id == project,
                    CATALOG.c.connection == connection,
                    CATALOG.c.grant_generation == grant_generation,
                    CATALOG.c.superseded_at.is_(None),
                )
                .order_by(CATALOG.c.kind, CATALOG.c.name)
            ).all()
        return [_load(row, CatalogEntry) for row in rows]

    def review_catalog(
        self,
        project: UUID,
        connection: UUID,
        decisions: Sequence[tuple[UUID, str, Literal["approved", "rejected"], str | None]],
        audit: ExternalAuditEvent,
    ) -> list[CatalogEntry]:
        reviewed: list[CatalogEntry] = []
        with self._tx() as session:
            for entry_id, entry_digest, decision, _note in decisions:
                row = session.execute(
                    select(CATALOG.c.payload, CATALOG.c.fingerprint)
                    .where(
                        CATALOG.c.project_id == project,
                        CATALOG.c.id == entry_id,
                        CATALOG.c.connection == connection,
                        CATALOG.c.entry_digest == entry_digest,
                        CATALOG.c.superseded_at.is_(None),
                        CATALOG.c.expires_at > text("now()"),
                    )
                    .with_for_update()
                ).first()
                if row is None:
                    raise ExternalError("revision_conflict", "EXTERNAL_CATALOG_ENTRY_CHANGED")
                entry: CatalogEntry = _load(row, CatalogEntry).model_copy(
                    update={"review_status": decision}
                )
                payload = _payload(entry)
                session.execute(
                    update(CATALOG)
                    .where(CATALOG.c.project_id == project, CATALOG.c.id == entry_id)
                    .values(
                        payload=payload,
                        fingerprint=fingerprint(payload),
                        review_status=decision,
                        reviewed_at=text("now()"),
                    )
                )
                reviewed.append(entry)
            self._audit(session, audit)
        return reviewed

    def expire_catalog(self, project: UUID, connection: UUID, at: datetime) -> int:
        with self._tx() as session:
            result = session.execute(
                update(CATALOG)
                .where(
                    CATALOG.c.project_id == project,
                    CATALOG.c.connection == connection,
                    CATALOG.c.superseded_at.is_(None),
                )
                .values(superseded_at=at)
            )
        return int(result.rowcount or 0)

    # ---------------------------------------------------------- CI profiles

    def insert_ci_profile(
        self, profile: CIExecutionProfile, audit: ExternalAuditEvent
    ) -> CIExecutionProfile:
        payload = _payload(profile)
        try:
            with self._tx() as session:
                session.execute(
                    insert(CI_PROFILES).values(
                        project_id=profile.project,
                        id=profile.id,
                        created_at=profile.created_at,
                        payload=payload,
                        fingerprint=fingerprint(payload),
                        connection=profile.connection,
                        profile_digest=profile.digest,
                        review_status=profile.review_status,
                        revision=profile.revision,
                    )
                )
                self._audit(session, audit)
        except IntegrityError:
            raise ExternalError("revision_conflict", "EXTERNAL_CI_PROFILE_EXISTS") from None
        return profile

    def ci_profile(self, project: UUID, profile: UUID) -> CIExecutionProfile:
        with self._tx() as session:
            row = session.execute(
                select(CI_PROFILES.c.payload, CI_PROFILES.c.fingerprint).where(
                    CI_PROFILES.c.project_id == project, CI_PROFILES.c.id == profile
                )
            ).first()
        if row is None:
            raise ExternalError("not_found", "EXTERNAL_CI_PROFILE_NOT_FOUND")
        return _load(row, CIExecutionProfile)

    def list_ci_profiles(self, project: UUID, cursor: str | None, limit: int) -> Page:
        return self._page(
            CI_PROFILES,
            "ci_profiles",
            project,
            cursor,
            limit,
            CIExecutionProfile,
            lambda item: _payload(item) | {"digest": item.digest},
        )

    def update_ci_profile(
        self, profile: CIExecutionProfile, expected_revision: int, audit: ExternalAuditEvent
    ) -> CIExecutionProfile:
        if profile.revision != expected_revision + 1:
            raise ExternalError("invalid", "EXTERNAL_REVISION_STEP_INVALID")
        payload = _payload(profile)
        with self._tx() as session:
            result = session.execute(
                update(CI_PROFILES)
                .where(
                    CI_PROFILES.c.project_id == profile.project,
                    CI_PROFILES.c.id == profile.id,
                    CI_PROFILES.c.revision == expected_revision,
                )
                .values(
                    payload=payload,
                    fingerprint=fingerprint(payload),
                    profile_digest=profile.digest,
                    review_status=profile.review_status,
                    revision=profile.revision,
                    updated_at=text("now()"),
                )
            )
            if result.rowcount != 1:
                raise ExternalError("revision_conflict", "EXTERNAL_CI_PROFILE_REVISION_CHANGED")
            self._audit(session, audit)
        return profile

    # ------------------------------------------------------------- previews

    def insert_preview(
        self, preview: ExternalPreview, audit: ExternalAuditEvent
    ) -> ExternalPreview:
        payload = _payload(preview)
        try:
            with self._tx() as session:
                session.execute(
                    insert(PREVIEWS).values(
                        project_id=preview.project,
                        id=preview.id,
                        created_at=preview.created_at,
                        payload=payload,
                        fingerprint=fingerprint(payload),
                        connection=preview.connection,
                        request_id=preview.request_id,
                        session_digest=preview.session_digest[:64],
                        target_key=preview.target,
                        grant_generation=preview.grant_generation,
                        ci_profile=preview.ci_profile,
                        preview_digest=preview.digest,
                        state=preview.state,
                        expires_at=preview.expires_at,
                    )
                )
                self._audit(session, audit)
        except IntegrityError:
            raise ExternalError("revision_conflict", "EXTERNAL_REQUEST_ID_REUSED") from None
        return preview

    def preview(self, project: UUID, preview: UUID) -> ExternalPreview:
        with self._tx() as session:
            row = session.execute(
                select(PREVIEWS.c.payload, PREVIEWS.c.fingerprint).where(
                    PREVIEWS.c.project_id == project, PREVIEWS.c.id == preview
                )
            ).first()
        if row is None:
            raise ExternalError("not_found", "EXTERNAL_PREVIEW_NOT_FOUND")
        return _load(row, ExternalPreview)

    def _set_preview_state(
        self, session: Session, preview: ExternalPreview, state: Literal["approved", "invalidated"]
    ) -> None:
        payload = _payload(preview.model_copy(update={"state": state}))
        session.execute(
            update(PREVIEWS)
            .where(PREVIEWS.c.project_id == preview.project, PREVIEWS.c.id == preview.id)
            .values(payload=payload, fingerprint=fingerprint(payload), state=state)
        )

    def invalidate_previews(self, project: UUID, connection: UUID) -> int:
        with self._tx() as session:
            rows = session.execute(
                select(PREVIEWS.c.payload, PREVIEWS.c.fingerprint)
                .where(
                    PREVIEWS.c.project_id == project,
                    PREVIEWS.c.connection == connection,
                    PREVIEWS.c.state == "open",
                )
                .with_for_update()
            ).all()
            for row in rows:
                self._set_preview_state(session, _load(row, ExternalPreview), "invalidated")
        return len(rows)

    # ------------------------------------------------------------ admission

    def admit(
        self,
        project: UUID,
        preview: UUID,
        preview_digest: str,
        approval: ExternalApproval,
        attempt: ExternalAttempt,
        audit: ExternalAuditEvent,
        recheck: Callable[[ExternalPreview], None],
    ) -> ExternalAttempt:
        try:
            with self._tx() as session:
                row = session.execute(
                    select(PREVIEWS.c.payload, PREVIEWS.c.fingerprint)
                    .where(PREVIEWS.c.project_id == project, PREVIEWS.c.id == preview)
                    .with_for_update()
                ).first()
                if row is None:
                    raise ExternalError("not_found", "EXTERNAL_PREVIEW_NOT_FOUND")
                locked = _load(row, ExternalPreview)
                owner = session.execute(
                    select(CONNECTIONS.c.payload, CONNECTIONS.c.fingerprint)
                    .where(
                        CONNECTIONS.c.project_id == project,
                        CONNECTIONS.c.id == locked.connection,
                    )
                    .with_for_update(read=True)
                ).first()
                if owner is None:
                    raise ExternalError("stale_authority", "EXTERNAL_CONNECTION_NOT_FOUND")
                connection = _load(owner, ConnectionRecord)
                if connection.status != "active" or (
                    connection.grant_generation != locked.grant_generation
                ):
                    raise ExternalError("stale_authority", "EXTERNAL_GRANT_CHANGED")
                if locked.ci_profile is not None:
                    profile_row = session.execute(
                        select(CI_PROFILES.c.payload, CI_PROFILES.c.fingerprint)
                        .where(
                            CI_PROFILES.c.project_id == project,
                            CI_PROFILES.c.id == locked.ci_profile,
                        )
                        .with_for_update(read=True)
                    ).first()
                    profile = _load(profile_row, CIExecutionProfile) if profile_row else None
                    if (
                        profile is None
                        or profile.review_status != "approved"
                        or (profile.digest != locked.ci_profile_digest)
                    ):
                        raise ExternalError("stale_authority", "EXTERNAL_CI_PROFILE_CHANGED")
                if locked.digest != preview_digest:
                    raise ExternalError("revision_conflict", "EXTERNAL_PREVIEW_DIGEST_MISMATCH")
                recheck(locked)
                taken = session.execute(
                    select(APPROVALS.c.id).where(
                        APPROVALS.c.project_id == project, APPROVALS.c.preview == preview
                    )
                ).first()
                if taken is not None:
                    raise ExternalError("revision_conflict", "EXTERNAL_PREVIEW_ALREADY_APPROVED")
                blocking = session.execute(
                    select(ATTEMPTS.c.id).where(
                        ATTEMPTS.c.project_id == project,
                        ATTEMPTS.c.target_key == attempt.target_key,
                        ATTEMPTS.c.state.in_(sorted(UNRESOLVED_STATES)),
                        ATTEMPTS.c.reconciliation.notin_(
                            ["confirmed_delivered", "confirmed_not_delivered"]
                        ),
                    )
                ).first()
                if blocking is not None:
                    raise ExternalError(
                        "duplicate_intent",
                        "EXTERNAL_DUPLICATE_INTENT_UNRESOLVED",
                        attempt=blocking.id,
                    )
                approval_payload = _payload(approval)
                session.execute(
                    insert(APPROVALS).values(
                        project_id=project,
                        id=approval.id,
                        created_at=approval.approved_at,
                        payload=approval_payload,
                        fingerprint=fingerprint(approval_payload),
                        preview=preview,
                        auth_channel=approval.auth_channel,
                        session_digest=approval.session_digest[:64],
                        consumed_at=approval.consumed_at,
                    )
                )
                self._insert_attempt(session, attempt)
                self._set_preview_state(session, locked, "approved")
                self._audit(session, audit)
        except IntegrityError:
            raise ExternalError("duplicate_intent", "EXTERNAL_ADMISSION_CONFLICT") from None
        return attempt

    def _insert_attempt(self, session: Session, attempt: ExternalAttempt) -> None:
        payload = _payload(attempt)
        session.execute(
            insert(ATTEMPTS).values(
                project_id=attempt.project,
                id=attempt.id,
                created_at=attempt.created_at,
                payload=payload,
                fingerprint=fingerprint(payload),
                approval=attempt.approval,
                preview=attempt.preview,
                connection=attempt.connection,
                operation=attempt.operation,
                target_key=attempt.target_key,
                state=attempt.state,
                reconciliation=attempt.reconciliation,
                permit_digest=attempt.permit_digest,
                permit_nonce_digest=attempt.permit_nonce_digest,
                revision=attempt.revision,
            )
        )

    def _locked_attempt(self, session: Session, project: UUID, attempt: UUID) -> ExternalAttempt:
        row = session.execute(
            select(ATTEMPTS.c.payload, ATTEMPTS.c.fingerprint)
            .where(ATTEMPTS.c.project_id == project, ATTEMPTS.c.id == attempt)
            .with_for_update()
        ).first()
        if row is None:
            raise ExternalError("not_found", "EXTERNAL_ATTEMPT_NOT_FOUND")
        return _load(row, ExternalAttempt)

    def _write_attempt(self, session: Session, record: ExternalAttempt) -> None:
        payload = _payload(record)
        session.execute(
            update(ATTEMPTS)
            .where(ATTEMPTS.c.project_id == record.project, ATTEMPTS.c.id == record.id)
            .values(
                payload=payload,
                fingerprint=fingerprint(payload),
                state=record.state,
                reconciliation=record.reconciliation,
                permit_digest=record.permit_digest,
                permit_nonce_digest=record.permit_nonce_digest,
                revision=record.revision,
                updated_at=record.updated_at,
            )
        )

    def begin_dispatch(
        self,
        project: UUID,
        attempt: UUID,
        grant_generation: int,
        permit_digest: str,
        nonce_digest: str,
        audit: ExternalAuditEvent,
    ) -> ExternalAttempt:
        with self._tx() as session:
            current = self._locked_attempt(session, project, attempt)
            owner = session.execute(
                select(CONNECTIONS.c.payload, CONNECTIONS.c.fingerprint)
                .where(CONNECTIONS.c.project_id == project, CONNECTIONS.c.id == current.connection)
                .with_for_update(read=True)
            ).first()
            connection = _load(owner, ConnectionRecord) if owner else None
            if (
                connection is None
                or connection.status != "active"
                or connection.grant_generation != grant_generation
            ):
                raise ExternalError("stale_authority", "EXTERNAL_GRANT_CHANGED")
            if current.state != "admitted" or current.permit_digest is not None:
                raise ExternalError("stale_authority", "EXTERNAL_ATTEMPT_NOT_ADMITTED")
            updated: ExternalAttempt = current.model_copy(
                update={
                    "state": "dispatching",
                    "permit_digest": permit_digest,
                    "permit_nonce_digest": nonce_digest,
                    "revision": current.revision + 1,
                    "updated_at": audit.at,
                }
            )
            self._write_attempt(session, updated)
            self._audit(session, audit)
        return updated

    def settle(
        self,
        project: UUID,
        attempt: UUID,
        expected: Sequence[AttemptState],
        result: ExternalEffectResult,
        reconciliation: ReconciliationStatus,
        observed_at: datetime,
        audit: ExternalAuditEvent,
    ) -> ExternalAttempt:
        with self._tx() as session:
            current = self._locked_attempt(session, project, attempt)
            if current.state not in expected:
                if current.state == "delivery_unknown" and result.state != "delivery_unknown":
                    # A late receipt after recovery is preserved without advancing the attempt.
                    late = dict(current.observed)
                    late["late_receipt"] = {
                        "state": result.state,
                        "code": result.code,
                        "remote_ids": result.remote_ids,
                    }
                    updated_late: ExternalAttempt = current.model_copy(
                        update={
                            "observed": late,
                            "revision": current.revision + 1,
                            "updated_at": observed_at,
                        }
                    )
                    self._write_attempt(session, updated_late)
                    self._audit(session, audit)
                    return updated_late
                raise ExternalError(
                    "revision_conflict", "EXTERNAL_ATTEMPT_STATE_CHANGED", attempt=attempt
                )
            updated: ExternalAttempt = current.model_copy(
                update={
                    "state": result.state,
                    "remote_ids": dict(current.remote_ids) | dict(result.remote_ids),
                    "observed": dict(result.observed),
                    "failure_class": result.failure_class or result.code,
                    "reconciliation": reconciliation,
                    "result_digest": digest(
                        [result.remote_ids, result.observed], domain="external-attempt-result.v1"
                    ),
                    "observed_at": observed_at,
                    "updated_at": observed_at,
                    "revision": current.revision + 1,
                }
            )
            self._write_attempt(session, updated)
            self._audit(session, audit)
        return updated

    def observe(
        self,
        project: UUID,
        attempt: UUID,
        observed: Json,
        observed_at: datetime,
        audit: ExternalAuditEvent,
    ) -> ExternalAttempt:
        with self._tx() as session:
            current = self._locked_attempt(session, project, attempt)
            if current.state != "succeeded":
                raise ExternalError(
                    "revision_conflict", "EXTERNAL_ATTEMPT_STATE_CHANGED", attempt=attempt
                )
            merged = dict(current.observed) | observed
            updated: ExternalAttempt = current.model_copy(
                update={
                    "observed": merged,
                    "result_digest": digest(
                        [current.remote_ids, merged], domain="external-attempt-result.v1"
                    ),
                    "updated_at": observed_at,
                    "revision": current.revision + 1,
                }
            )
            self._write_attempt(session, updated)
            self._audit(session, audit)
        return updated

    def record_observation(
        self, project: UUID, attempt: UUID, result: ExternalReadResult, payload: Json
    ) -> None:
        body: Json = {"result": _payload(result), "data": payload}
        with self._tx() as session:
            session.execute(
                pg_insert(OBSERVATIONS)
                .values(
                    project_id=project,
                    id=attempt,
                    payload=body,
                    fingerprint=fingerprint(body),
                    attempt=attempt,
                )
                .on_conflict_do_nothing()
            )

    def observation(self, project: UUID, attempt: UUID) -> Json | None:
        with self._tx() as session:
            row = session.execute(
                select(OBSERVATIONS.c.payload, OBSERVATIONS.c.fingerprint).where(
                    OBSERVATIONS.c.project_id == project, OBSERVATIONS.c.attempt == attempt
                )
            ).first()
        if row is None:
            return None
        if fingerprint(row.payload) != row.fingerprint:
            raise ExternalError("stale_authority", "EXTERNAL_RECORD_INTEGRITY_FAILED")
        return cast(Json, row.payload)

    def record_reconciliation(
        self,
        event: ReconciliationEvent,
        result: ExternalEffectResult | None,
        audit: ExternalAuditEvent,
    ) -> ExternalAttempt:
        payload = _payload(event)
        with self._tx() as session:
            current = self._locked_attempt(session, event.project, event.attempt)
            if current.state != "delivery_unknown" or not current.unresolved:
                raise ExternalError("revision_conflict", "EXTERNAL_ATTEMPT_NOT_UNRESOLVED")
            session.execute(
                insert(RECONCILIATIONS).values(
                    project_id=event.project,
                    id=event.id,
                    created_at=event.observed_at,
                    payload=payload,
                    fingerprint=fingerprint(payload),
                    attempt=event.attempt,
                    outcome=event.outcome,
                )
            )
            remote = dict(current.remote_ids) | (dict(result.remote_ids) if result else {})
            updated: ExternalAttempt = current.model_copy(
                update={
                    "reconciliation": event.outcome,
                    "remote_ids": remote,
                    "revision": current.revision + 1,
                    "updated_at": event.observed_at,
                }
            )
            self._write_attempt(session, updated)
            self._audit(session, audit)
        return updated

    def attempt(self, project: UUID, attempt: UUID) -> ExternalAttempt:
        with self._tx() as session:
            row = session.execute(
                select(ATTEMPTS.c.payload, ATTEMPTS.c.fingerprint).where(
                    ATTEMPTS.c.project_id == project, ATTEMPTS.c.id == attempt
                )
            ).first()
        if row is None:
            raise ExternalError("not_found", "EXTERNAL_ATTEMPT_NOT_FOUND")
        return _load(row, ExternalAttempt)

    def list_attempts(self, project: UUID, cursor: str | None, limit: int) -> Page:
        return self._page(
            ATTEMPTS,
            "attempts",
            project,
            cursor,
            limit,
            ExternalAttempt,
            lambda item: _payload(item) | {"unresolved": item.unresolved},
        )

    def reconciliations(self, project: UUID, attempt: UUID) -> list[ReconciliationEvent]:
        with self._tx() as session:
            rows = session.execute(
                select(RECONCILIATIONS.c.payload, RECONCILIATIONS.c.fingerprint)
                .where(
                    RECONCILIATIONS.c.project_id == project,
                    RECONCILIATIONS.c.attempt == attempt,
                )
                .order_by(RECONCILIATIONS.c.created_at)
                .limit(64)
            ).all()
        return [_load(row, ReconciliationEvent) for row in rows]

    def stale_attempts(
        self, project: UUID, older_than: datetime, limit: int
    ) -> list[ExternalAttempt]:
        with self._tx() as session:
            rows = session.execute(
                select(ATTEMPTS.c.payload, ATTEMPTS.c.fingerprint)
                .where(
                    ATTEMPTS.c.project_id == project,
                    ATTEMPTS.c.state.in_(["admitted", "dispatching"]),
                    ATTEMPTS.c.updated_at < older_than,
                )
                .order_by(ATTEMPTS.c.updated_at)
                .limit(max(1, min(limit, 256)))
            ).all()
        return [_load(row, ExternalAttempt) for row in rows]
