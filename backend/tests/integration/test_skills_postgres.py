from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import sessionmaker

from alembic import command
from buildlens.domain.external import ExternalError
from buildlens.domain.skills import ImportSession, SkillAuditEvent
from buildlens.infrastructure.persistence.skills import SqlAlchemySkillStore

DB_URL = os.environ.get(
    "BUILDLENS_TEST_SKILLS_URL",
    "postgresql+psycopg://buildlens:buildlens_test@127.0.0.1:55442/buildlens_test",
)


@pytest.mark.integration
def test_skills_postgres_chunks_isolation_and_downgrade_refusal() -> None:
    engine = create_engine(DB_URL, future=True)
    factory = sessionmaker(bind=engine, future=True)
    store = SqlAlchemySkillStore(factory)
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
                    "name": f"s36-test-{pid.hex[:8]}",
                    "root_path": f"/tmp/buildlens-s36-{pid.hex[:8]}",
                    "now": now,
                },
            )

    try:
        session = ImportSession(
            id=uuid4(),
            project=project_a,
            request_id=uuid4(),
            session_digest="c" * 64,
            expected_total_bytes=6,
            expected_digest="a" * 64,
            received_bytes=0,
            next_offset=0,
            state="open",
            created_at=now,
            expires_at=now + timedelta(minutes=15),
        )
        audit = SkillAuditEvent(
            id=uuid4(),
            project=project_a,
            at=now,
            actor="terminal",
            auth_channel="terminal",
            action="skill.import_open",
            decision="allowed",
            subject_kind="import",
            subject_id=session.id,
            code="TEST_OPEN",
        )
        store.insert_session(session, audit)
        # Cross-project read is denied with not_found.
        with pytest.raises(ExternalError) as exc:
            store.session(project_b, session.id)
        assert exc.value.kind == "not_found"
        assert store.session(project_a, session.id).id == session.id

        # Contiguous chunk succeeds; duplicate offset fails DB constraint.
        updated = store.append_chunk(session, 0, b"abc", now)
        assert updated.next_offset == 3
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO skill_import_chunks "
                        "(project_id, session, chunk_offset, length, digest, data) "
                        "VALUES (:p, :s, 0, 3, :d, :data)"
                    ),
                    {"p": project_a, "s": session.id, "d": "b" * 64, "data": b"xyz"},
                )

        # Populated downgrade of 0043_skills MUST refuse.
        cfg = Config("alembic.ini")
        cfg.set_main_option("sqlalchemy.url", DB_URL)
        with pytest.raises(DBAPIError, match="Refusing to discard retained"):
            command.downgrade(cfg, "0042_external")
    finally:
        with engine.begin() as conn:
            for tbl in (
                "skill_requests",
                "skill_audit_events",
                "skill_run_steps",
                "skill_runs",
                "skill_trust_events",
                "skill_dependencies",
                "skill_import_chunks",
                "skill_import_sessions",
            ):
                conn.execute(
                    text(f"DELETE FROM {tbl} WHERE project_id IN (:a, :b)"),
                    {"a": project_a, "b": project_b},
                )
            conn.execute(
                text(
                    "UPDATE skill_packages SET current_version = NULL "
                    "WHERE project_id IN (:a, :b)"
                ),
                {"a": project_a, "b": project_b},
            )
            conn.execute(
                text("DELETE FROM skill_versions WHERE project_id IN (:a, :b)"),
                {"a": project_a, "b": project_b},
            )
            conn.execute(
                text("DELETE FROM skill_packages WHERE project_id IN (:a, :b)"),
                {"a": project_a, "b": project_b},
            )
            conn.execute(
                text("DELETE FROM projects WHERE id IN (:a, :b)"),
                {"a": project_a, "b": project_b},
            )
        engine.dispose()
