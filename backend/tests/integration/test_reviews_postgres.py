from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from alembic.config import Config
from sqlalchemy import Engine, text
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


@pytest.mark.integration
def test_reviews_postgres_isolation_active_policy_and_downgrade_refusal(pg_engine: Engine) -> None:
    engine = pg_engine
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


@pytest.mark.integration
def test_review_decisions_and_advisory_history_round_trip(
    pg_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from buildlens.application.external_actions import Actor
    from buildlens.core.config import Settings
    from buildlens.domain.knowledge import MemoryInput
    from buildlens.domain.reviews import DEFAULT_LIMITS
    from buildlens.domain.source import digest
    from buildlens.infrastructure.persistence import knowledge_schema as k
    from buildlens.infrastructure.persistence.project_memory import Memory
    from buildlens.infrastructure.reviews_evidence import ProjectDecisions
    from tests.unit.test_reviews_correctness import CALL, FN, ORIGIN, PROJECT, REQUIRED, service

    factory = sessionmaker(bind=pg_engine)
    state = SimpleNamespace(session_factory=factory, settings=Settings(environment="test"))
    memory = ProjectDecisions(state)
    with pg_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO projects (id,name,root_path,created_at,updated_at) "
                "VALUES (:id,'review','/tmp/review',now(),now())"
            ),
            {"id": PROJECT},
        )
        for status, share, label in (
            ("accepted", True, "usable"),
            ("accepted", False, "private"),
            ("accepted", True, "stale"),
            ("provisional", True, "draft"),
        ):
            entry, version = uuid4(), uuid4()
            item = MemoryInput(
                claim=uuid4(),
                snapshot=ORIGIN.base,
                category="decision",
                anchor="app/a.py",
                text=label,
                share=share,
            )
            payload = {"item": item.model_dump(mode="json"), "status": status}
            conn.execute(
                k.MEMORY.insert().values(
                    project_id=PROJECT,
                    id=entry,
                    category="decision",
                    visibility="project" if share else "private",
                    head=version,
                    payload={},
                    fingerprint=digest({}),
                )
            )
            conn.execute(
                k.VERSIONS.insert().values(
                    project_id=PROJECT,
                    id=version,
                    entry=entry,
                    generation=1,
                    payload=payload,
                    fingerprint=digest(payload),
                )
            )
    monkeypatch.setattr(Memory, "eligible", lambda self, item: item.text != "stale")
    cutoff = datetime.now(UTC)
    assert [n.summary for n in memory.notes(PROJECT, ["app/a.py"], cutoff)] == ["usable"]
    assert not memory.notes(PROJECT, ["app/a.py"], datetime(2000, 1, 1, tzinfo=UTC))
    assert not memory.notes(uuid4(), ["app/a.py"], cutoff)
    store = SqlAlchemyReviewStore(factory)
    svc = service({"app/a.py": FN, "use.py": CALL}, {"app/a.py": REQUIRED, "use.py": CALL}, store)
    analysis = svc._analyze(PROJECT, ORIGIN, None, "exact", DEFAULT_LIMITS, None)
    run = svc._settle_review(
        PROJECT,
        Actor("terminal", "a" * 64),
        uuid4(),
        ORIGIN,
        "review",
        "exact",
        DEFAULT_LIMITS,
        analysis,
        analysis.report.drafts,
        "off",
    )
    assert store.review(PROJECT, run.id) == run
    summary = store.reviews(PROJECT, None, 10).items[0]
    assert summary["enforcement"] == "advisory" and summary["would_block"] == 1
    assert store.history(PROJECT, run.id)[0].finding == store.findings(PROJECT, run.id)[0].id
