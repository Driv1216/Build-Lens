from __future__ import annotations

import os
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import sessionmaker

from buildlens.domain.external import ConnectionRecord, CredentialRef, ExternalError
from buildlens.infrastructure.persistence.external import SqlAlchemyExternalStore

DB_URL = os.environ.get(
    "BUILDLENS_TEST_EXTERNAL_URL",
    "postgresql+psycopg://buildlens:buildlens_test@127.0.0.1:55442/buildlens_test",
)


@pytest.mark.integration
def test_external_postgres_constraints_and_downgrade_refusal() -> None:
    engine = create_engine(DB_URL, future=True)
    factory = sessionmaker(bind=engine, future=True)
    store = SqlAlchemyExternalStore(factory)
    project_a = uuid4()
    project_b = uuid4()
    now = datetime.now(UTC)

    with engine.begin() as conn:
        for pid in (project_a, project_b):
            conn.execute(
                text(
                    "INSERT INTO projects (id, name, root_path, created_at, updated_at) "
                    "VALUES (:id, :name, :root_path, :now, :now) "
                    "ON CONFLICT DO NOTHING"
                ),
                {
                    "id": pid,
                    "name": f"g-test-{pid.hex[:8]}",
                    "root_path": f"/tmp/buildlens-g-test-{pid.hex[:8]}",
                    "now": now,
                },
            )

    try:
        # 1. Insert connection via SqlAlchemyExternalStore and read back.
        record = ConnectionRecord(
            id=uuid4(),
            project=project_a,
            provider="github",
            protocol="mcp",
            origin="https://api.github.com",
            resource="octo/repo",
            tenant="octo",
            audience="https://api.github.com/mcp",
            scopes=("repo:read",),
            credential_ref=CredentialRef(store="test", service="github", account="gh"),
            grant_generation=1,
            status="active",
            created_at=now,
        )
        from buildlens.domain.external import ExternalAuditEvent

        audit = ExternalAuditEvent(
            id=uuid4(),
            project=project_a,
            at=now,
            actor="terminal",
            auth_channel="terminal",
            action="connection.create",
            decision="allowed",
            subject_kind="connection",
            code="TEST_CREATE",
            subject_id=record.id,
        )
        store.insert_connection(record, audit)
        loaded = store.connection(project_a, record.id)
        assert loaded is not None and loaded.id == record.id

        # 2. Cross-project read raises not_found (project isolation).
        with pytest.raises(ExternalError) as exc:
            store.connection(project_b, record.id)
        assert exc.value.code == "EXTERNAL_CONNECTION_NOT_FOUND"

        # 3. Composite FK rejects cross-project catalog reference.
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO external_catalog_entries "
                        "(project_id, id, payload, fingerprint, connection, grant_generation, "
                        " namespace, kind, name, entry_digest, review_status, expires_at) "
                        "VALUES (:p, :id, '{}'::jsonb, :fp, :c, 1, :ns, 'tool', 't', :d, "
                        "'quarantined', :exp)"
                    ),
                    {
                        "p": project_b,
                        "id": uuid4(),
                        "fp": "a" * 64,
                        "c": record.id,
                        "ns": "n" * 64,
                        "d": "b" * 64,
                        "exp": now,
                    },
                )

        # 4. Partial unique index ux_external_attempts_target blocks two unresolved attempts.
        preview_id_1, preview_id_2 = uuid4(), uuid4()
        approval_id_1, approval_id_2 = uuid4(), uuid4()
        with engine.begin() as conn:
            for pid_val, aid_val, req_id in (
                (preview_id_1, approval_id_1, uuid4()),
                (preview_id_2, approval_id_2, uuid4()),
            ):
                conn.execute(
                    text(
                        "INSERT INTO external_previews "
                        "(project_id, id, payload, fingerprint, connection, request_id, "
                        " session_digest, target_key, grant_generation, preview_digest, "
                        " state, expires_at) "
                        "VALUES (:p, :id, '{}'::jsonb, :fp, :c, :r, :s, :t, 1, :d, "
                        " 'approved', :exp)"
                    ),
                    {
                        "p": project_a,
                        "id": pid_val,
                        "fp": "a" * 64,
                        "c": record.id,
                        "r": req_id,
                        "s": "s" * 64,
                        "t": "same-target",
                        "d": "d" * 64,
                        "exp": now,
                    },
                )
                conn.execute(
                    text(
                        "INSERT INTO external_approvals "
                        "(project_id, id, payload, fingerprint, preview, auth_channel, "
                        " session_digest) "
                        "VALUES (:p, :id, '{}'::jsonb, :fp, :pv, 'paired_browser', :s)"
                    ),
                    {
                        "p": project_a,
                        "id": aid_val,
                        "fp": "a" * 64,
                        "pv": pid_val,
                        "s": "s" * 64,
                    },
                )
            conn.execute(
                text(
                    "INSERT INTO external_attempts "
                    "(project_id, id, payload, fingerprint, approval, preview, connection, "
                    " operation, target_key, state, reconciliation, permit_digest, revision) "
                    "VALUES (:p, :id, '{}'::jsonb, :fp, :a, :pv, :c, 'op', 'same-target', "
                    "'delivery_unknown', 'pending', :pd, 1)"
                ),
                {
                    "p": project_a,
                    "id": uuid4(),
                    "fp": "a" * 64,
                    "a": approval_id_1,
                    "pv": preview_id_1,
                    "c": record.id,
                    "pd": "p" * 64,
                },
            )
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO external_attempts "
                        "(project_id, id, payload, fingerprint, approval, preview, connection, "
                        " operation, target_key, state, reconciliation, revision) "
                        "VALUES (:p, :id, '{}'::jsonb, :fp, :a, :pv, :c, 'op', 'same-target', "
                        "'admitted', 'not_required', 1)"
                    ),
                    {
                        "p": project_a,
                        "id": uuid4(),
                        "fp": "a" * 64,
                        "a": approval_id_2,
                        "pv": preview_id_2,
                        "c": record.id,
                    },
                )

        # 5. Request-ID reuse keeps the original content hash and response.
        from buildlens.application.external_ports import StoredResponse

        req_id = uuid4()
        original = StoredResponse(
            request_id=req_id, operation="test.op", content_hash="h" * 64, response={"ok": True}
        )
        store.store_response(project_a, original)
        duplicate = StoredResponse(
            request_id=req_id, operation="test.op", content_hash="x" * 64, response={"ok": False}
        )
        kept = store.store_response(project_a, duplicate)
        assert kept.content_hash == "h" * 64 and kept.response == {"ok": True}
        same = store.stored_response(project_a, req_id, "test.op")
        assert same is not None and same.content_hash == "h" * 64 and same.response == {"ok": True}

        # 6. Populated downgrade of 0042_external MUST refuse (keep DB at 0044_reviews afterward).
        from alembic.config import Config

        from alembic import command

        cfg = Config("alembic.ini")
        cfg.set_main_option("sqlalchemy.url", DB_URL)
        try:
            with pytest.raises(DBAPIError, match="Refusing to discard retained evidence"):
                command.downgrade(cfg, "0041_visual_verification")
        finally:
            command.upgrade(cfg, "head")
    finally:
        with engine.begin() as conn:
            for tbl in (
                "external_requests",
                "external_audit_events",
                "external_reconciliations",
                "external_observations",
                "external_attempts",
                "external_approvals",
                "external_previews",
                "external_ci_profiles",
                "external_catalog_entries",
                "external_connections",
            ):
                conn.execute(
                    text(f"DELETE FROM {tbl} WHERE project_id IN (:a, :b)"),
                    {"a": project_a, "b": project_b},
                )
            conn.execute(
                text("DELETE FROM projects WHERE id IN (:a, :b)"), {"a": project_a, "b": project_b}
            )
        engine.dispose()
