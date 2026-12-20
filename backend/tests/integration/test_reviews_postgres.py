from __future__ import annotations

import os
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import sessionmaker

from alembic import command
from buildlens.application.reviews_policy import DEFAULT_POLICY
from buildlens.domain.reviews import (
    ReviewAuditEvent,
    ReviewPolicy,
    StoredResponse,
    policy_digest,
)
from buildlens.infrastructure.persistence.reviews import SqlAlchemyReviewStore

DB_URL = os.environ.get(
    "BUILDLENS_TEST_REVIEWS_URL",
    "postgresql+psycopg://buildlens:buildlens_test@127.0.0.1:55442/buildlens_test",
)


@pytest.mark.integration
def test_reviews_postgres_isolation_active_policy_and_downgrade_refusal() -> None:
    engine = create_engine(DB_URL, future=True)
    factory = sessionmaker(bind=engine, future=True)
    store = SqlAlchemyReviewStore(factory)
    project_a = uuid4()
    project_b = uuid4()
    now = datetime.now(UTC)

    with engine.begin() as conn:
        for pid in (project_a, project_b):
            conn.execute(
                text(
                    "INSERT INTO projects (id, name, root_path, created_at, updated_at) "
                    "VALUES (:id, :name, :root_path, :now, :now)"
                ),
                {
                    "id": pid,
                    "name": f"s37-test-{pid.hex[:8]}",
                    "root_path": f"/tmp/buildlens-s37-{pid.hex[:8]}",
                    "now": now,
                },
            )

    try:
        p1 = ReviewPolicy(
            id=uuid4(),
            project=project_a,
            revision=1,
            author="terminal",
            auth_channel="terminal",
            effective_at=now,
            body=DEFAULT_POLICY,
            digest=policy_digest(project_a, 1, "terminal", now, DEFAULT_POLICY),
            state="active",
            activated_at=now,
            created_at=now,
        )
        audit = ReviewAuditEvent(
            id=uuid4(),
            project=project_a,
            at=now,
            actor="terminal",
            auth_channel="terminal",
            action="review.policy_propose",
            decision="allowed",
            subject_kind="policy",
            subject_id=p1.id,
            code="TEST_POLICY",
        )
        store.insert_policy(p1, audit)

        # Cross-project policy read MUST fail.
        with pytest.raises(Exception, match="REVIEW_POLICY_NOT_FOUND"):
            store.policy(project_b, p1.id)
        assert store.policy(project_a, p1.id).id == p1.id

        # Second active policy in the same project MUST violate ux_review_policies_active.
        p2 = p1.model_copy(
            update={
                "id": uuid4(),
                "revision": 2,
                "digest": policy_digest(project_a, 2, "terminal", now, DEFAULT_POLICY),
            }
        )
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO review_policies "
                        "(project_id, id, created_at, payload, fingerprint, revision, digest, "
                        " state, auth_channel, effective_at, record_revision, updated_at) "
                        "VALUES (:p, :id, :now, '{}'::jsonb, :fp, 2, :d, 'active', "
                        " 'terminal', :now, 1, :now)"
                    ),
                    {
                        "p": project_a,
                        "id": p2.id,
                        "now": now,
                        "fp": "f" * 64,
                        "d": p2.digest,
                    },
                )

        # Idempotent request store preserves first stored response.
        req_id = uuid4()
        first = store.store_response(
            project_a,
            StoredResponse(
                request_id=req_id,
                operation="review.test",
                content_hash="1" * 64,
                response={"ok": True},
            ),
        )
        second = store.store_response(
            project_a,
            StoredResponse(
                request_id=req_id,
                operation="review.test",
                content_hash="2" * 64,
                response={"ok": False},
            ),
        )
        assert first.content_hash == second.content_hash == "1" * 64

        # Populated downgrade of 0044_reviews MUST refuse.
        cfg = Config("alembic.ini")
        cfg.set_main_option("sqlalchemy.url", DB_URL)
        with pytest.raises(DBAPIError, match="Refusing to discard retained"):
            command.downgrade(cfg, "0043_skills")
    finally:
        with engine.begin() as conn:
            for tbl in (
                "review_requests",
                "review_audit_events",
                "review_publications",
                "review_exceptions",
                "review_policies",
                "review_history",
                "review_findings",
                "review_matches",
                "review_declarations",
                "review_paths",
                "review_runs",
            ):
                conn.execute(
                    text(f"DELETE FROM {tbl} WHERE project_id IN (:a, :b)"),
                    {"a": project_a, "b": project_b},
                )
            conn.execute(
                text("DELETE FROM projects WHERE id IN (:a, :b)"),
                {"a": project_a, "b": project_b},
            )
        engine.dispose()
