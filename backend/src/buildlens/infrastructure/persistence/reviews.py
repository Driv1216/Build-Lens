"""PostgreSQL store for Stage 37 semantic review and project enforcement.

Short transactions with a statement timeout. Row locks are taken only around compare-and-set
transitions (policy and exception activation, publication settlement) and never held across
I/O: the service parses sources, reads remote observations and sends approved publications
outside every transaction. Each row's ``payload`` is the full immutable record and
``fingerprint`` its digest, verified on every read. Historical reviews are never rewritten.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from typing import Any, TypeVar, cast
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import Table, and_, func, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from buildlens.application.external_ports import Page
from buildlens.domain.external import Json
from buildlens.domain.reviews import (
    Declaration,
    DeclarationMatch,
    Finding,
    HistoryEntry,
    PathRow,
    Publication,
    ReviewAuditEvent,
    ReviewException,
    ReviewPolicy,
    ReviewRun,
    StoredResponse,
    review_digest,
    review_error,
)
from buildlens.infrastructure.persistence.external import decode_cursor, encode_cursor
from buildlens.infrastructure.persistence.reviews_schema import (
    AUDIT,
    DECLARATIONS,
    EXCEPTIONS,
    FINDINGS,
    HISTORY,
    MATCHES,
    PATHS,
    POLICIES,
    PUBLICATIONS,
    REQUESTS,
    RUNS,
)

M = TypeVar("M", bound=BaseModel)
_TIMEOUT = text("SET LOCAL statement_timeout = '5000ms'")
_MAX_PAGE = 100
_MAX_CHILD_PAGE = 500


def fingerprint(payload: Json) -> str:
    return review_digest(payload, domain="review-row.v1")


def _payload(model: BaseModel) -> Json:
    return cast(Json, model.model_dump(mode="json"))


def _row(model: BaseModel) -> dict[str, object]:
    payload = _payload(model)
    return {"payload": payload, "fingerprint": fingerprint(payload)}


def _load(row: Any, model: type[M]) -> M:
    payload = row.payload
    if not isinstance(payload, dict) or fingerprint(payload) != row.fingerprint:
        raise review_error("stale_authority", "REVIEW_RECORD_INTEGRITY_FAILED")
    return cast(M, model.model_validate(payload))


def review_summary(run: ReviewRun) -> Json:
    return {
        "id": str(run.id),
        "origin": run.origin,
        "series": run.series,
        "state": run.state,
        "created_at": run.created_at.isoformat(),
        "comparison_digest": run.comparison.digest,
        "outcome": run.recommendation.outcome,
        "clearance": run.recommendation.clearance,
        "enforcement": run.recommendation.enforcement,
        "would_block": len(run.recommendation.would_block),
        "limits": list(run.recommendation.limits),
        "withheld": list(run.recommendation.withheld),
        "unassessed_paths": run.coverage.unassessed_paths,
        "manifest": run.coverage.manifest,
        "continuation": run.coverage.continuation,
        "counts": dict(run.counts),
    }


class SqlAlchemyReviewStore:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self._sessions = sessions

    @contextmanager
    def _tx(self) -> Iterator[Session]:
        with self._sessions.begin() as session:
            session.execute(_TIMEOUT)
            yield session

    # ------------------------------------------------------------------ shared

    def _audit(self, session: Session, event: ReviewAuditEvent | None) -> None:
        if event is None:
            return
        session.execute(
            insert(AUDIT).values(
                project_id=event.project,
                id=event.id,
                created_at=event.at,
                action=event.action,
                decision=event.decision,
                subject_id=event.subject_id,
                **_row(event),
            )
        )

    def _one(self, table: Table, project: UUID, ident: UUID, model: type[M], code: str) -> M:
        with self._tx() as session:
            row = session.execute(
                select(table.c.payload, table.c.fingerprint).where(
                    table.c.project_id == project, table.c.id == ident
                )
            ).first()
        if row is None:
            raise review_error("not_found", code)
        return _load(row, model)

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
            created, ident = decode_cursor("reviews." + kind, project, cursor)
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
            cursor=encode_cursor("reviews." + kind, project, last.created_at, last.id)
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
            raise review_error("unavailable", "REVIEW_REQUEST_STORE_FAILED")
        return stored

    def append_audit(self, event: ReviewAuditEvent) -> None:
        with self._tx() as session:
            self._audit(session, event)

    def list_audit(self, project: UUID, cursor: str | None, limit: int) -> Page:
        return self._page(AUDIT, "audit", project, cursor, limit, ReviewAuditEvent)

    # ------------------------------------------------------------------ reviews

    def insert_review(
        self,
        run: ReviewRun,
        paths: Sequence[PathRow],
        declarations: Sequence[Declaration],
        matches: Sequence[DeclarationMatch],
        findings: Sequence[Finding],
        history: Sequence[HistoryEntry],
        audit: ReviewAuditEvent,
    ) -> ReviewRun:
        project = run.project
        try:
            with self._tx() as session:
                session.execute(
                    insert(RUNS).values(
                        project_id=project,
                        id=run.id,
                        created_at=run.created_at,
                        request_id=run.request_id,
                        origin=run.origin,
                        series=run.series,
                        previous_review=run.previous_review,
                        comparison_digest=run.comparison.digest,
                        state=run.state,
                        revision=run.revision,
                        **_row(run),
                    )
                )
                if paths:
                    session.execute(
                        insert(PATHS),
                        [
                            {
                                "project_id": project,
                                "review_id": run.id,
                                "ordinal": item.ordinal,
                                "path": item.path,
                                "status": item.status,
                                **_row(item),
                            }
                            for item in paths
                        ],
                    )
                if declarations:
                    session.execute(
                        insert(DECLARATIONS),
                        [
                            {
                                "project_id": project,
                                "review_id": run.id,
                                "side": item.side,
                                "key": item.key,
                                "path": item.path,
                                **_row(item),
                            }
                            for item in declarations
                        ],
                    )
                if matches:
                    session.execute(
                        insert(MATCHES),
                        [
                            {
                                "project_id": project,
                                "review_id": run.id,
                                "ordinal": item.ordinal,
                                "kind": item.kind,
                                **_row(item),
                            }
                            for item in matches
                        ],
                    )
                if findings:
                    session.execute(
                        insert(FINDINGS),
                        [
                            {
                                "project_id": project,
                                "id": item.id,
                                "created_at": item.created_at,
                                "review_id": run.id,
                                "cause_fingerprint": item.cause_fingerprint,
                                "rule": item.rule,
                                "evidence_class": item.evidence_class,
                                "severity": item.severity,
                                **_row(item),
                            }
                            for item in findings
                        ],
                    )
                if history:
                    session.execute(
                        insert(HISTORY),
                        [
                            {
                                "project_id": project,
                                "review_id": run.id,
                                "cause_fingerprint": item.cause_fingerprint,
                                "state": item.state,
                                "previous_review": item.previous_review,
                                "previous_finding": item.previous_finding,
                                "finding": item.finding,
                                "created_at": run.created_at,
                                **_row(item),
                            }
                            for item in history
                        ],
                    )
                self._audit(session, audit)
        except IntegrityError:
            raise review_error("revision_conflict", "REVIEW_RECORD_CONFLICT") from None
        return run

    def review(self, project: UUID, review: UUID) -> ReviewRun:
        return self._one(RUNS, project, review, ReviewRun, "REVIEW_NOT_FOUND")

    def reviews(self, project: UUID, cursor: str | None, limit: int) -> Page:
        return self._page(RUNS, "runs", project, cursor, limit, ReviewRun, review_summary)

    def latest_in_series(self, project: UUID, series: str) -> ReviewRun | None:
        with self._tx() as session:
            row = session.execute(
                select(RUNS.c.payload, RUNS.c.fingerprint)
                .where(RUNS.c.project_id == project, RUNS.c.series == series)
                .order_by(RUNS.c.created_at.desc(), RUNS.c.id.desc())
                .limit(1)
            ).first()
        return _load(row, ReviewRun) if row is not None else None

    def recent_reviews(self, project: UUID, limit: int) -> list[ReviewRun]:
        with self._tx() as session:
            rows = session.execute(
                select(RUNS.c.payload, RUNS.c.fingerprint)
                .where(RUNS.c.project_id == project)
                .order_by(RUNS.c.created_at.desc(), RUNS.c.id.desc())
                .limit(max(1, min(limit, _MAX_PAGE)))
            ).all()
        return [_load(row, ReviewRun) for row in rows]

    def paths(
        self, project: UUID, review: UUID, after: int, limit: int, status: str | None
    ) -> list[PathRow]:
        query = select(PATHS.c.payload, PATHS.c.fingerprint).where(
            PATHS.c.project_id == project, PATHS.c.review_id == review, PATHS.c.ordinal > after
        )
        if status is not None:
            query = query.where(PATHS.c.status == status)
        query = query.order_by(PATHS.c.ordinal).limit(max(1, min(limit, _MAX_CHILD_PAGE)))
        with self._tx() as session:
            rows = session.execute(query).all()
        return [_load(row, PathRow) for row in rows]

    def declarations(
        self, project: UUID, review: UUID, after: str, limit: int, side: str | None
    ) -> list[Declaration]:
        query = select(DECLARATIONS.c.payload, DECLARATIONS.c.fingerprint).where(
            DECLARATIONS.c.project_id == project,
            DECLARATIONS.c.review_id == review,
            DECLARATIONS.c.key > after,
        )
        if side is not None:
            query = query.where(DECLARATIONS.c.side == side)
        query = query.order_by(DECLARATIONS.c.key, DECLARATIONS.c.side).limit(
            max(1, min(limit, _MAX_CHILD_PAGE))
        )
        with self._tx() as session:
            rows = session.execute(query).all()
        return [_load(row, Declaration) for row in rows]

    def matches(
        self, project: UUID, review: UUID, after: int, limit: int, kind: str | None
    ) -> list[DeclarationMatch]:
        query = select(MATCHES.c.payload, MATCHES.c.fingerprint).where(
            MATCHES.c.project_id == project,
            MATCHES.c.review_id == review,
            MATCHES.c.ordinal > after,
        )
        if kind is not None:
            query = query.where(MATCHES.c.kind == kind)
        query = query.order_by(MATCHES.c.ordinal).limit(max(1, min(limit, _MAX_CHILD_PAGE)))
        with self._tx() as session:
            rows = session.execute(query).all()
        return [_load(row, DeclarationMatch) for row in rows]

    def findings(self, project: UUID, review: UUID) -> list[Finding]:
        with self._tx() as session:
            rows = session.execute(
                select(FINDINGS.c.payload, FINDINGS.c.fingerprint)
                .where(FINDINGS.c.project_id == project, FINDINGS.c.review_id == review)
                .order_by(FINDINGS.c.created_at, FINDINGS.c.id)
                .limit(2048)
            ).all()
        return [_load(row, Finding) for row in rows]

    def finding(self, project: UUID, finding: UUID) -> Finding:
        return self._one(FINDINGS, project, finding, Finding, "REVIEW_FINDING_NOT_FOUND")

    def history(self, project: UUID, review: UUID) -> list[HistoryEntry]:
        with self._tx() as session:
            rows = session.execute(
                select(HISTORY.c.payload, HISTORY.c.fingerprint)
                .where(HISTORY.c.project_id == project, HISTORY.c.review_id == review)
                .order_by(HISTORY.c.cause_fingerprint)
            ).all()
        return [_load(row, HistoryEntry) for row in rows]

    def cause_history(self, project: UUID, fingerprint: str, limit: int) -> list[Finding]:
        with self._tx() as session:
            rows = session.execute(
                select(FINDINGS.c.payload, FINDINGS.c.fingerprint)
                .where(
                    FINDINGS.c.project_id == project, FINDINGS.c.cause_fingerprint == fingerprint
                )
                .order_by(FINDINGS.c.created_at.desc(), FINDINGS.c.id.desc())
                .limit(max(1, min(limit, _MAX_PAGE)))
            ).all()
        return [_load(row, Finding) for row in rows]

    # ------------------------------------------------------------------ policies

    @staticmethod
    def _policy_values(item: ReviewPolicy) -> dict[str, object]:
        return dict(
            state=item.state,
            activated_at=item.activated_at,
            superseded_at=item.superseded_at,
            record_revision=item.record_revision,
            **_row(item),
        )

    def next_policy_revision(self, project: UUID) -> int:
        with self._tx() as session:
            current = session.scalar(
                select(func.max(POLICIES.c.revision)).where(POLICIES.c.project_id == project)
            )
        return int(current or 0) + 1

    def insert_policy(self, policy: ReviewPolicy, audit: ReviewAuditEvent) -> ReviewPolicy:
        try:
            with self._tx() as session:
                session.execute(
                    insert(POLICIES).values(
                        project_id=policy.project,
                        id=policy.id,
                        created_at=policy.created_at,
                        revision=policy.revision,
                        digest=policy.digest,
                        auth_channel=policy.auth_channel,
                        effective_at=policy.effective_at,
                        **self._policy_values(policy),
                    )
                )
                self._audit(session, audit)
        except IntegrityError:
            raise review_error("revision_conflict", "REVIEW_POLICY_REVISION_EXISTS") from None
        return policy

    def policy(self, project: UUID, policy: UUID) -> ReviewPolicy:
        return self._one(POLICIES, project, policy, ReviewPolicy, "REVIEW_POLICY_NOT_FOUND")

    def policies(self, project: UUID, cursor: str | None, limit: int) -> Page:
        return self._page(POLICIES, "policies", project, cursor, limit, ReviewPolicy)

    def active_policy(self, project: UUID) -> ReviewPolicy | None:
        with self._tx() as session:
            row = session.execute(
                select(POLICIES.c.payload, POLICIES.c.fingerprint).where(
                    POLICIES.c.project_id == project, POLICIES.c.state == "active"
                )
            ).first()
        return _load(row, ReviewPolicy) if row is not None else None

    def activate_policy(
        self,
        project: UUID,
        policy: UUID,
        expected_revision: int,
        at: datetime,
        audit: ReviewAuditEvent,
    ) -> ReviewPolicy:
        """Supersede the active revision and activate this one in one transaction. The partial
        unique index keeps at most one active revision per project under concurrency."""
        try:
            with self._tx() as session:
                rows = session.execute(
                    select(POLICIES.c.id, POLICIES.c.payload, POLICIES.c.fingerprint)
                    .where(
                        POLICIES.c.project_id == project,
                        (POLICIES.c.id == policy) | (POLICIES.c.state == "active"),
                    )
                    .order_by(POLICIES.c.id)
                    .with_for_update()
                ).all()
                target = next((row for row in rows if row.id == policy), None)
                if target is None:
                    raise review_error("not_found", "REVIEW_POLICY_NOT_FOUND")
                current = _load(target, ReviewPolicy)
                if current.record_revision != expected_revision or current.state != "proposed":
                    raise review_error("revision_conflict", "REVIEW_POLICY_REVISION_CHANGED")
                for row in rows:
                    if row.id == policy:
                        continue
                    previous = _load(row, ReviewPolicy).model_copy(
                        update={
                            "state": "superseded",
                            "superseded_at": at,
                            "record_revision": _load(row, ReviewPolicy).record_revision + 1,
                        }
                    )
                    session.execute(
                        update(POLICIES)
                        .where(POLICIES.c.project_id == project, POLICIES.c.id == row.id)
                        .values(updated_at=text("now()"), **self._policy_values(previous))
                    )
                activated: ReviewPolicy = current.model_copy(
                    update={
                        "state": "active",
                        "activated_at": at,
                        "record_revision": current.record_revision + 1,
                    }
                )
                session.execute(
                    update(POLICIES)
                    .where(POLICIES.c.project_id == project, POLICIES.c.id == policy)
                    .values(updated_at=text("now()"), **self._policy_values(activated))
                )
                self._audit(session, audit)
        except IntegrityError:
            raise review_error("revision_conflict", "REVIEW_POLICY_ACTIVATION_CONFLICT") from None
        return activated

    # ------------------------------------------------------------------ exceptions

    @staticmethod
    def _exception_values(item: ReviewException) -> dict[str, object]:
        return dict(state=item.state, record_revision=item.record_revision, **_row(item))

    def insert_exception(self, item: ReviewException, audit: ReviewAuditEvent) -> ReviewException:
        try:
            with self._tx() as session:
                session.execute(
                    insert(EXCEPTIONS).values(
                        project_id=item.project,
                        id=item.id,
                        created_at=item.created_at,
                        policy=item.policy,
                        cause_fingerprint=item.cause_fingerprint,
                        rule=item.rule,
                        expires_at=item.expires_at,
                        digest=item.digest,
                        **self._exception_values(item),
                    )
                )
                self._audit(session, audit)
        except IntegrityError:
            raise review_error("duplicate_intent", "REVIEW_EXCEPTION_EXISTS") from None
        return item

    def exception(self, project: UUID, exception: UUID) -> ReviewException:
        return self._one(
            EXCEPTIONS, project, exception, ReviewException, "REVIEW_EXCEPTION_NOT_FOUND"
        )

    def exceptions(self, project: UUID, policy: UUID | None) -> list[ReviewException]:
        query = select(EXCEPTIONS.c.payload, EXCEPTIONS.c.fingerprint).where(
            EXCEPTIONS.c.project_id == project
        )
        if policy is not None:
            query = query.where(EXCEPTIONS.c.policy == policy)
        query = query.order_by(EXCEPTIONS.c.created_at.desc(), EXCEPTIONS.c.id.desc()).limit(512)
        with self._tx() as session:
            rows = session.execute(query).all()
        return [_load(row, ReviewException) for row in rows]

    def activate_exception(
        self,
        project: UUID,
        exception: UUID,
        expected_revision: int,
        at: datetime,
        audit: ReviewAuditEvent,
    ) -> ReviewException:
        with self._tx() as session:
            row = session.execute(
                select(EXCEPTIONS.c.payload, EXCEPTIONS.c.fingerprint)
                .where(EXCEPTIONS.c.project_id == project, EXCEPTIONS.c.id == exception)
                .with_for_update()
            ).first()
            if row is None:
                raise review_error("not_found", "REVIEW_EXCEPTION_NOT_FOUND")
            current = _load(row, ReviewException)
            if current.record_revision != expected_revision or current.state != "proposed":
                raise review_error("revision_conflict", "REVIEW_EXCEPTION_REVISION_CHANGED")
            if current.expires_at <= at:
                raise review_error("stale_authority", "REVIEW_EXCEPTION_EXPIRED")
            activated: ReviewException = current.model_copy(
                update={
                    "state": "active",
                    "activated_at": at,
                    "record_revision": current.record_revision + 1,
                }
            )
            session.execute(
                update(EXCEPTIONS)
                .where(EXCEPTIONS.c.project_id == project, EXCEPTIONS.c.id == exception)
                .values(updated_at=text("now()"), **self._exception_values(activated))
            )
            self._audit(session, audit)
        return activated

    # ------------------------------------------------------------------ publications

    @staticmethod
    def _publication_values(item: Publication) -> dict[str, object]:
        return dict(
            state=item.state,
            external_attempt=item.external_attempt,
            revision=item.revision,
            **_row(item),
        )

    def insert_publication(self, item: Publication, audit: ReviewAuditEvent) -> Publication:
        try:
            with self._tx() as session:
                session.execute(
                    insert(PUBLICATIONS).values(
                        project_id=item.project,
                        id=item.id,
                        created_at=item.created_at,
                        request_id=item.request_id,
                        review_id=item.review,
                        policy=item.policy,
                        commit_sha=item.commit,
                        **self._publication_values(item),
                    )
                )
                self._audit(session, audit)
        except IntegrityError:
            raise review_error("revision_conflict", "REVIEW_PUBLICATION_EXISTS") from None
        return item

    def publication(self, project: UUID, publication: UUID) -> Publication:
        return self._one(
            PUBLICATIONS, project, publication, Publication, "REVIEW_PUBLICATION_NOT_FOUND"
        )

    def publications(self, project: UUID, review: UUID) -> list[Publication]:
        with self._tx() as session:
            rows = session.execute(
                select(PUBLICATIONS.c.payload, PUBLICATIONS.c.fingerprint)
                .where(PUBLICATIONS.c.project_id == project, PUBLICATIONS.c.review_id == review)
                .order_by(PUBLICATIONS.c.created_at.desc(), PUBLICATIONS.c.id.desc())
                .limit(_MAX_PAGE)
            ).all()
        return [_load(row, Publication) for row in rows]

    def update_publication(
        self, item: Publication, expected_revision: int, audit: ReviewAuditEvent
    ) -> Publication:
        if item.revision != expected_revision + 1:
            raise review_error("invalid", "REVIEW_REVISION_STEP_INVALID")
        with self._tx() as session:
            result = session.execute(
                update(PUBLICATIONS)
                .where(
                    PUBLICATIONS.c.project_id == item.project,
                    PUBLICATIONS.c.id == item.id,
                    PUBLICATIONS.c.revision == expected_revision,
                )
                .values(updated_at=text("now()"), **self._publication_values(item))
            )
            if result.rowcount != 1:
                raise review_error("revision_conflict", "REVIEW_PUBLICATION_REVISION_CHANGED")
            self._audit(session, audit)
        return item
