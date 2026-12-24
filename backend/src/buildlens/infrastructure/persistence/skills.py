"""PostgreSQL store for Stage 36 reusable engineering skills.

Short transactions with a statement timeout. Row locks are taken only around compare-and-set
transitions (chunk appends, trust decisions, step and run transitions) and never held across
I/O: the service dispatches native work, reads quarantine bytes and inspects linked records
outside every transaction. Each row's ``payload`` is the full immutable record and
``fingerprint`` its digest, verified on every read.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Literal, TypeVar, cast
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import Table, and_, delete, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from buildlens.application.external_ports import Page
from buildlens.domain.external import Json, digest
from buildlens.domain.skills import (
    ImportSession,
    SkillAuditEvent,
    SkillPackage,
    SkillRun,
    SkillRunStep,
    SkillVersion,
    StepStatus,
    StoredResponse,
    TrustEvent,
    skill_error,
)
from buildlens.infrastructure.persistence.external import decode_cursor, encode_cursor
from buildlens.infrastructure.persistence.skills_schema import (
    AUDIT,
    CHUNKS,
    DEPENDENCIES,
    PACKAGES,
    REQUESTS,
    RUNS,
    SESSIONS,
    STEPS,
    TRUST_EVENTS,
    VERSIONS,
)

M = TypeVar("M", bound=BaseModel)
_TIMEOUT = text("SET LOCAL statement_timeout = '2500ms'")
_MAX_PAGE = 100


def fingerprint(payload: Json) -> str:
    result: str = digest(payload, domain="skill-row.v1")
    return result


def _payload(model: BaseModel) -> Json:
    return cast(Json, model.model_dump(mode="json", by_alias=False))


def _load(row: Any, model: type[M]) -> M:
    payload = row.payload
    if not isinstance(payload, dict) or fingerprint(payload) != row.fingerprint:
        raise skill_error("stale_authority", "SKILL_RECORD_INTEGRITY_FAILED")
    return cast(M, model.model_validate(payload))


class SqlAlchemySkillStore:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self._sessions = sessions

    @contextmanager
    def _tx(self) -> Iterator[Session]:
        with self._sessions.begin() as session:
            session.execute(_TIMEOUT)
            yield session

    # ------------------------------------------------------------------ shared

    def _audit(self, session: Session, event: SkillAuditEvent | None) -> None:
        if event is None:
            return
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
        where: Any = None,
    ) -> Page:
        size = max(1, min(limit, _MAX_PAGE))
        query = select(table.c.id, table.c.created_at, table.c.payload, table.c.fingerprint).where(
            table.c.project_id == project
        )
        if where is not None:
            query = query.where(where)
        if cursor:
            created, ident = decode_cursor("skills." + kind, project, cursor)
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
            cursor=encode_cursor("skills." + kind, project, last.created_at, last.id)
            if last
            else None,
        )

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
            raise skill_error("unavailable", "SKILL_REQUEST_STORE_FAILED")
        return stored

    def append_audit(self, event: SkillAuditEvent) -> None:
        with self._tx() as session:
            self._audit(session, event)

    def list_audit(self, project: UUID, cursor: str | None, limit: int) -> Page:
        return self._page(AUDIT, "audit", project, cursor, limit, SkillAuditEvent)

    # ------------------------------------------------------------------ import sessions

    @staticmethod
    def _session_values(item: ImportSession) -> dict[str, object]:
        payload = _payload(item)
        return dict(
            payload=payload,
            fingerprint=fingerprint(payload),
            state=item.state,
            expected_total_bytes=item.expected_total_bytes,
            expected_digest=item.expected_digest,
            received_bytes=item.received_bytes,
            next_offset=item.next_offset,
            expires_at=item.expires_at,
            committed_version=item.committed_version,
            rejection_reason=item.rejection_reason,
            revision=item.revision,
        )

    def insert_session(self, item: ImportSession, audit: SkillAuditEvent) -> ImportSession:
        try:
            with self._tx() as session:
                session.execute(
                    insert(SESSIONS).values(
                        project_id=item.project,
                        id=item.id,
                        created_at=item.created_at,
                        request_id=item.request_id,
                        **self._session_values(item),
                    )
                )
                self._audit(session, audit)
        except IntegrityError:
            raise skill_error("revision_conflict", "SKILL_UPLOAD_EXISTS") from None
        return item

    def session(self, project: UUID, session_id: UUID) -> ImportSession:
        with self._tx() as session:
            row = session.execute(
                select(SESSIONS.c.payload, SESSIONS.c.fingerprint).where(
                    SESSIONS.c.project_id == project, SESSIONS.c.id == session_id
                )
            ).first()
        if row is None:
            raise skill_error("not_found", "SKILL_UPLOAD_NOT_FOUND")
        return _load(row, ImportSession)

    def append_chunk(
        self, item: ImportSession, offset: int, data: bytes, at: datetime
    ) -> ImportSession:
        """Contiguous append under the session row lock: the offset must equal the stored
        next offset and the running total cannot exceed the declared length."""
        try:
            with self._tx() as session:
                row = session.execute(
                    select(SESSIONS.c.payload, SESSIONS.c.fingerprint)
                    .where(SESSIONS.c.project_id == item.project, SESSIONS.c.id == item.id)
                    .with_for_update()
                ).first()
                if row is None:
                    raise skill_error("not_found", "SKILL_UPLOAD_NOT_FOUND")
                current = _load(row, ImportSession)
                if current.revision != item.revision or current.state != "open":
                    raise skill_error("revision_conflict", "SKILL_UPLOAD_REVISION_CHANGED")
                if current.expires_at <= at:
                    raise skill_error("stale_authority", "SKILL_UPLOAD_EXPIRED")
                if offset != current.next_offset:
                    raise skill_error(
                        "revision_conflict",
                        "SKILL_CHUNK_OVERLAP"
                        if offset < current.next_offset
                        else "SKILL_CHUNK_GAP",
                    )
                if current.received_bytes + len(data) > current.expected_total_bytes:
                    raise skill_error("exhausted_budget", "SKILL_CHUNK_EXCEEDS_TOTAL")
                session.execute(
                    insert(CHUNKS).values(
                        project_id=item.project,
                        session=item.id,
                        chunk_offset=offset,
                        length=len(data),
                        digest=hashlib.sha256(data).hexdigest(),
                        data=data,
                    )
                )
                updated: ImportSession = current.model_copy(
                    update={
                        "received_bytes": current.received_bytes + len(data),
                        "next_offset": current.next_offset + len(data),
                        "chunks": current.chunks + 1,
                        "revision": current.revision + 1,
                    }
                )
                session.execute(
                    update(SESSIONS)
                    .where(SESSIONS.c.project_id == item.project, SESSIONS.c.id == item.id)
                    .values(updated_at=text("now()"), **self._session_values(updated))
                )
        except IntegrityError:
            raise skill_error("revision_conflict", "SKILL_CHUNK_OVERLAP") from None
        return updated

    def chunks(self, project: UUID, session_id: UUID, limit: int) -> bytes:
        with self._tx() as session:
            rows = session.execute(
                select(CHUNKS.c.chunk_offset, CHUNKS.c.length, CHUNKS.c.digest, CHUNKS.c.data)
                .where(CHUNKS.c.project_id == project, CHUNKS.c.session == session_id)
                .order_by(CHUNKS.c.chunk_offset)
            ).all()
        data = bytearray()
        for row in rows:
            body = bytes(row.data)
            if (
                row.chunk_offset != len(data)
                or len(body) != row.length
                or hashlib.sha256(body).hexdigest() != row.digest
            ):
                raise skill_error("stale_authority", "SKILL_UPLOAD_INTEGRITY_FAILED")
            data.extend(body)
            if len(data) > limit:
                raise skill_error("exhausted_budget", "SKILL_ARCHIVE_TOO_LARGE")
        return bytes(data)

    def settle_session(
        self, item: ImportSession, expected_revision: int, audit: SkillAuditEvent
    ) -> ImportSession:
        """Commit, reject or expire an open session. Settled sessions keep no chunk bytes
        (a rejection retains only its reason and digest)."""
        if item.revision != expected_revision + 1:
            raise skill_error("invalid", "SKILL_REVISION_STEP_INVALID")
        with self._tx() as session:
            result = session.execute(
                update(SESSIONS)
                .where(
                    SESSIONS.c.project_id == item.project,
                    SESSIONS.c.id == item.id,
                    SESSIONS.c.revision == expected_revision,
                    SESSIONS.c.state == "open",
                )
                .values(updated_at=text("now()"), **self._session_values(item))
            )
            if result.rowcount != 1:
                raise skill_error("revision_conflict", "SKILL_UPLOAD_REVISION_CHANGED")
            if item.state in {"committed", "rejected", "expired"}:
                session.execute(
                    delete(CHUNKS).where(
                        CHUNKS.c.project_id == item.project, CHUNKS.c.session == item.id
                    )
                )
            self._audit(session, audit)
        return item

    # ------------------------------------------------------------------ packages, versions

    @staticmethod
    def _package_values(item: SkillPackage) -> dict[str, object]:
        payload = _payload(item)
        return dict(
            payload=payload,
            fingerprint=fingerprint(payload),
            source=item.source,
            namespace=item.namespace,
            name=item.name,
            current_version=item.current_version,
            revision=item.revision,
        )

    @staticmethod
    def _version_values(item: SkillVersion) -> dict[str, object]:
        payload = _payload(item)
        return dict(
            payload=payload,
            fingerprint=fingerprint(payload),
            package=item.package,
            version=item.version,
            content_digest=item.content_digest,
            closure_digest=item.closure_digest,
            source_revision=item.source_revision,
            trust_status=item.trust_status,
            guidance_only=item.guidance_only,
            previous_version=item.previous_version,
            revision=item.revision,
        )

    def package_by_name(self, project: UUID, namespace: str, name: str) -> SkillPackage | None:
        with self._tx() as session:
            row = session.execute(
                select(PACKAGES.c.payload, PACKAGES.c.fingerprint).where(
                    PACKAGES.c.project_id == project,
                    PACKAGES.c.namespace == namespace,
                    PACKAGES.c.name == name,
                )
            ).first()
        return _load(row, SkillPackage) if row is not None else None

    def package(self, project: UUID, package: UUID) -> SkillPackage:
        with self._tx() as session:
            row = session.execute(
                select(PACKAGES.c.payload, PACKAGES.c.fingerprint).where(
                    PACKAGES.c.project_id == project, PACKAGES.c.id == package
                )
            ).first()
        if row is None:
            raise skill_error("not_found", "SKILL_PACKAGE_NOT_FOUND")
        return _load(row, SkillPackage)

    def insert_version(
        self,
        package: SkillPackage,
        version: SkillVersion,
        audit: SkillAuditEvent,
        *,
        new_package: bool,
    ) -> SkillVersion:
        if version.package != package.id or version.project != package.project:
            raise skill_error("invalid", "SKILL_VERSION_SCOPE_MISMATCH")
        try:
            with self._tx() as session:
                if new_package:
                    initial = package.model_copy(update={"current_version": None})
                    session.execute(
                        insert(PACKAGES).values(
                            project_id=package.project,
                            id=package.id,
                            created_at=package.created_at,
                            **self._package_values(initial),
                        )
                    )
                else:
                    locked = session.execute(
                        select(PACKAGES.c.revision)
                        .where(
                            PACKAGES.c.project_id == package.project, PACKAGES.c.id == package.id
                        )
                        .with_for_update()
                    ).first()
                    if locked is None:
                        raise skill_error("not_found", "SKILL_PACKAGE_NOT_FOUND")
                session.execute(
                    insert(VERSIONS).values(
                        project_id=version.project,
                        id=version.id,
                        created_at=version.created_at,
                        **self._version_values(version),
                    )
                )
                for pin in version.dependencies:
                    session.execute(
                        insert(DEPENDENCIES).values(
                            project_id=version.project,
                            version=version.id,
                            alias=pin.alias,
                            dependency_version=pin.version,
                            dependency_digest=pin.content_digest,
                            depth=pin.depth,
                        )
                    )
                if package.current_version == version.id:
                    current = self.package_row(session, package.project, package.id)
                    moved = current.model_copy(
                        update={"current_version": version.id, "revision": current.revision + 1}
                    )
                    session.execute(
                        update(PACKAGES)
                        .where(
                            PACKAGES.c.project_id == package.project, PACKAGES.c.id == package.id
                        )
                        .values(updated_at=text("now()"), **self._package_values(moved))
                    )
                self._audit(session, audit)
        except IntegrityError:
            raise skill_error("revision_conflict", "SKILL_VERSION_EXISTS") from None
        return version

    @staticmethod
    def package_row(session: Session, project: UUID, package: UUID) -> SkillPackage:
        row = session.execute(
            select(PACKAGES.c.payload, PACKAGES.c.fingerprint).where(
                PACKAGES.c.project_id == project, PACKAGES.c.id == package
            )
        ).first()
        if row is None:
            raise skill_error("not_found", "SKILL_PACKAGE_NOT_FOUND")
        return _load(row, SkillPackage)

    def version(self, project: UUID, version: UUID) -> SkillVersion:
        with self._tx() as session:
            row = session.execute(
                select(VERSIONS.c.payload, VERSIONS.c.fingerprint).where(
                    VERSIONS.c.project_id == project, VERSIONS.c.id == version
                )
            ).first()
        if row is None:
            raise skill_error("not_found", "SKILL_VERSION_NOT_FOUND")
        record = _load(row, SkillVersion)
        if record.project != project or record.id != version:
            raise skill_error("stale_authority", "SKILL_RECORD_INTEGRITY_FAILED")
        return record

    def version_by_digest(
        self, project: UUID, package: UUID, content_digest: str
    ) -> SkillVersion | None:
        with self._tx() as session:
            row = session.execute(
                select(VERSIONS.c.payload, VERSIONS.c.fingerprint).where(
                    VERSIONS.c.project_id == project,
                    VERSIONS.c.package == package,
                    VERSIONS.c.content_digest == content_digest,
                )
            ).first()
        return _load(row, SkillVersion) if row is not None else None

    def find_version(
        self, project: UUID, namespace: str, name: str, content_digest: str
    ) -> SkillVersion | None:
        with self._tx() as session:
            row = session.execute(
                select(VERSIONS.c.payload, VERSIONS.c.fingerprint)
                .select_from(
                    VERSIONS.join(
                        PACKAGES,
                        and_(
                            PACKAGES.c.project_id == VERSIONS.c.project_id,
                            PACKAGES.c.id == VERSIONS.c.package,
                        ),
                    )
                )
                .where(
                    VERSIONS.c.project_id == project,
                    PACKAGES.c.namespace == namespace,
                    PACKAGES.c.name == name,
                    VERSIONS.c.content_digest == content_digest,
                )
            ).first()
        return _load(row, SkillVersion) if row is not None else None

    def list_versions(
        self,
        project: UUID,
        cursor: str | None,
        limit: int,
        *,
        trust: tuple[str, ...] | None = None,
    ) -> Page:
        where = VERSIONS.c.trust_status.in_(trust) if trust else None
        return self._page(
            VERSIONS,
            "versions",
            project,
            cursor,
            limit,
            SkillVersion,
            lambda item: (
                _payload(item)
                | {
                    "qualified_name": item.qualified_name,
                    "executable": item.executable,
                    "untrusted_text": item.trust_status != "approved",
                }
            ),
            where,
        )

    def discoverable(self, project: UUID, limit: int) -> list[SkillVersion]:
        """Only the current, approved version of each package (never quarantined, rejected
        or revoked)."""
        with self._tx() as session:
            rows = session.execute(
                select(VERSIONS.c.payload, VERSIONS.c.fingerprint)
                .select_from(
                    VERSIONS.join(
                        PACKAGES,
                        and_(
                            PACKAGES.c.project_id == VERSIONS.c.project_id,
                            PACKAGES.c.current_version == VERSIONS.c.id,
                        ),
                    )
                )
                .where(VERSIONS.c.project_id == project, VERSIONS.c.trust_status == "approved")
                .order_by(PACKAGES.c.namespace, PACKAGES.c.name)
                .limit(max(1, min(limit, _MAX_PAGE)))
            ).all()
        return [_load(row, SkillVersion) for row in rows]

    def dependents(self, project: UUID, version: UUID) -> list[UUID]:
        """Every version whose pinned closure includes ``version`` (bounded by depth three)."""
        found: list[UUID] = []
        frontier = [version]
        with self._tx() as session:
            for _level in range(3):
                if not frontier:
                    break
                rows = session.execute(
                    select(DEPENDENCIES.c.version).where(
                        DEPENDENCIES.c.project_id == project,
                        DEPENDENCIES.c.dependency_version.in_(frontier),
                    )
                ).all()
                frontier = [row.version for row in rows if row.version not in found]
                found.extend(frontier)
        return sorted(set(found))

    def trust_events(self, project: UUID, version: UUID) -> list[TrustEvent]:
        with self._tx() as session:
            rows = session.execute(
                select(TRUST_EVENTS.c.payload, TRUST_EVENTS.c.fingerprint)
                .where(TRUST_EVENTS.c.project_id == project, TRUST_EVENTS.c.version == version)
                .order_by(TRUST_EVENTS.c.created_at, TRUST_EVENTS.c.id)
            ).all()
        return [_load(row, TrustEvent) for row in rows]

    def record_trust(
        self,
        version: SkillVersion,
        expected_revision: int,
        event: TrustEvent,
        current_pointer: UUID | None | Literal["keep"],
        audit: SkillAuditEvent,
    ) -> SkillVersion:
        if version.revision != expected_revision + 1 or event.version != version.id:
            raise skill_error("invalid", "SKILL_REVISION_STEP_INVALID")
        with self._tx() as session:
            result = session.execute(
                update(VERSIONS)
                .where(
                    VERSIONS.c.project_id == version.project,
                    VERSIONS.c.id == version.id,
                    VERSIONS.c.revision == expected_revision,
                    VERSIONS.c.closure_digest == event.closure_digest,
                )
                .values(updated_at=text("now()"), **self._version_values(version))
            )
            if result.rowcount != 1:
                raise skill_error("revision_conflict", "SKILL_VERSION_REVISION_CHANGED")
            payload = _payload(event)
            session.execute(
                insert(TRUST_EVENTS).values(
                    project_id=event.project,
                    id=event.id,
                    created_at=event.at,
                    payload=payload,
                    fingerprint=fingerprint(payload),
                    version=event.version,
                    decision=event.decision,
                    closure_digest=event.closure_digest,
                    auth_channel=event.auth_channel,
                    operator_trust=event.operator_trust,
                )
            )
            if current_pointer != "keep":
                locked = session.execute(
                    select(PACKAGES.c.payload, PACKAGES.c.fingerprint)
                    .where(
                        PACKAGES.c.project_id == version.project, PACKAGES.c.id == version.package
                    )
                    .with_for_update()
                ).first()
                if locked is None:
                    raise skill_error("not_found", "SKILL_PACKAGE_NOT_FOUND")
                package = _load(locked, SkillPackage)
                moved = package.model_copy(
                    update={"current_version": current_pointer, "revision": package.revision + 1}
                )
                session.execute(
                    update(PACKAGES)
                    .where(
                        PACKAGES.c.project_id == version.project, PACKAGES.c.id == version.package
                    )
                    .values(updated_at=text("now()"), **self._package_values(moved))
                )
            self._audit(session, audit)
        return version

    # ------------------------------------------------------------------ runs and steps

    @staticmethod
    def _run_values(run: SkillRun) -> dict[str, object]:
        payload = _payload(run)
        return dict(
            payload=payload,
            fingerprint=fingerprint(payload),
            version=run.version,
            state=run.state,
            verification_outcome=run.verification_outcome,
            revision=run.revision,
            correlation_id=run.correlation_id,
            pending_native_request_id=run.pending_native_request_id,
            steps_executed=run.usage.steps_executed,
            loaded_text_bytes=run.usage.loaded_text_bytes,
            evidence_bytes=run.usage.evidence_bytes,
            provider_calls=run.usage.provider_calls,
        )

    @staticmethod
    def _step_values(step: SkillRunStep) -> dict[str, object]:
        payload = _payload(step)
        return dict(
            payload=payload,
            fingerprint=fingerprint(payload),
            generation=step.generation,
            name=step.spec.name,
            operation=step.spec.operation,
            capability=step.spec.capability,
            status=step.status,
            inputs=step.inputs,
            pending_native_request_id=step.pending_native_request_id,
            attempt_ref=step.attempt_ref,
            result_ref=step.result_ref,
            output_digest=step.output_digest,
            loaded_ref_ids=list(step.loaded_ref_ids),
            bytes_loaded=step.bytes_loaded,
        )

    def insert_run(
        self, run: SkillRun, steps: Sequence[SkillRunStep], audit: SkillAuditEvent
    ) -> SkillRun:
        try:
            with self._tx() as session:
                session.execute(
                    insert(RUNS).values(
                        project_id=run.project,
                        id=run.id,
                        created_at=run.created_at,
                        request_id=run.request_id,
                        **self._run_values(run),
                    )
                )
                for step in steps:
                    if step.project != run.project or step.run != run.id:
                        raise skill_error("invalid", "SKILL_STEP_SCOPE_MISMATCH")
                    session.execute(
                        insert(STEPS).values(
                            project_id=run.project,
                            run_id=run.id,
                            ordinal=step.ordinal,
                            **self._step_values(step),
                        )
                    )
                self._audit(session, audit)
        except IntegrityError:
            raise skill_error("revision_conflict", "SKILL_RUN_EXISTS") from None
        return run

    def run(self, project: UUID, run: UUID) -> SkillRun:
        with self._tx() as session:
            row = session.execute(
                select(RUNS.c.payload, RUNS.c.fingerprint).where(
                    RUNS.c.project_id == project, RUNS.c.id == run
                )
            ).first()
        if row is None:
            raise skill_error("not_found", "SKILL_RUN_NOT_FOUND")
        return _load(row, SkillRun)

    def list_runs(self, project: UUID, cursor: str | None, limit: int) -> Page:
        return self._page(
            RUNS,
            "runs",
            project,
            cursor,
            limit,
            SkillRun,
            lambda item: {
                "id": str(item.id),
                "qualified_name": item.qualified_name,
                "version": str(item.version),
                "state": item.state,
                "verification": item.verification_outcome,
                "revision": item.revision,
                "created_at": item.created_at.isoformat(),
                "updated_at": item.updated_at.isoformat(),
            },
        )

    def steps(self, project: UUID, run: UUID) -> list[SkillRunStep]:
        with self._tx() as session:
            rows = session.execute(
                select(STEPS.c.payload, STEPS.c.fingerprint)
                .where(STEPS.c.project_id == project, STEPS.c.run_id == run)
                .order_by(STEPS.c.ordinal)
            ).all()
        return [_load(row, SkillRunStep) for row in rows]

    def _update_run(self, session: Session, run: SkillRun, expected_revision: int) -> None:
        if run.revision != expected_revision + 1:
            raise skill_error("invalid", "SKILL_REVISION_STEP_INVALID")
        result = session.execute(
            update(RUNS)
            .where(
                RUNS.c.project_id == run.project,
                RUNS.c.id == run.id,
                RUNS.c.revision == expected_revision,
            )
            .values(updated_at=text("now()"), **self._run_values(run))
        )
        if result.rowcount != 1:
            raise skill_error("revision_conflict", "SKILL_RUN_REVISION_CHANGED")

    def _write_step(
        self,
        session: Session,
        step: SkillRunStep,
        expected_generation: int,
        expected_status: tuple[StepStatus, ...],
    ) -> None:
        result = session.execute(
            update(STEPS)
            .where(
                STEPS.c.project_id == step.project,
                STEPS.c.run_id == step.run,
                STEPS.c.ordinal == step.ordinal,
                STEPS.c.generation == expected_generation,
                STEPS.c.status.in_(expected_status),
            )
            .values(updated_at=text("now()"), **self._step_values(step))
        )
        if result.rowcount != 1:
            raise skill_error("revision_conflict", "SKILL_STEP_GENERATION_CHANGED")

    @staticmethod
    def _require_trust(session: Session, project: UUID, versions: tuple[UUID, ...]) -> None:
        if not versions:
            return
        found = session.scalars(
            select(VERSIONS.c.trust_status)
            .where(VERSIONS.c.project_id == project, VERSIONS.c.id.in_(versions))
            .order_by(VERSIONS.c.id)
            .with_for_update(read=True)
        ).all()
        if "revoked" in found:
            raise skill_error("stale_authority", "SKILL_VERSION_REVOKED")
        if len(found) != len(set(versions)) or set(found) != {"approved"}:
            raise skill_error("stale_authority", "SKILL_VERSION_UNTRUSTED")

    def transition_step(
        self,
        step: SkillRunStep,
        expected_generation: int,
        expected_status: tuple[StepStatus, ...],
        run: SkillRun,
        expected_run_revision: int,
        audit: SkillAuditEvent | None,
        trusted: tuple[UUID, ...] = (),
    ) -> tuple[SkillRun, SkillRunStep]:
        """Compare-and-set ``(project, run, ordinal, generation)`` together with the run row in
        one short transaction. Either mismatch rolls both back. ``trusted`` versions are read
        under a share lock, so a revocation commits either before this (and stops it) or
        after it (and finds the step already admitted)."""
        if (
            step.generation != expected_generation + 1
            or step.run != run.id
            or (step.project != run.project)
        ):
            raise skill_error("invalid", "SKILL_STEP_TRANSITION_INVALID")
        try:
            with self._tx() as session:
                self._update_run(session, run, expected_run_revision)
                self._write_step(session, step, expected_generation, expected_status)
                self._require_trust(session, run.project, trusted)
                self._audit(session, audit)
        except IntegrityError:
            raise skill_error("duplicate_intent", "SKILL_STEP_IN_FLIGHT") from None
        return run, step

    def update_run(
        self, run: SkillRun, expected_revision: int, audit: SkillAuditEvent | None
    ) -> SkillRun:
        with self._tx() as session:
            self._update_run(session, run, expected_revision)
            self._audit(session, audit)
        return run

    def close_run(
        self,
        run: SkillRun,
        expected_revision: int,
        steps: Sequence[SkillRunStep],
        audit: SkillAuditEvent,
    ) -> None:
        if any(step.run != run.id or step.project != run.project for step in steps):
            raise skill_error("invalid", "SKILL_STEP_SCOPE_MISMATCH")
        with self._tx() as session:
            self._update_run(session, run, expected_revision)
            for step in steps:
                self._write_step(
                    session, step, step.generation - 1, ("pending", "waiting_approval")
                )
            self._audit(session, audit)
