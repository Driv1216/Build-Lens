"""Metadata parity for ``0043_skills`` (Stage 36 reusable engineering skills).

Every record is project scoped on both sides of each relationship. The SQLAlchemy store in
``skills.py`` writes through these tables; the raw-SQL migration must match them exactly so
``tests/integration/test_schema.py`` can verify the migrated schema against ``Base.metadata``.
"""

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    PrimaryKeyConstraint,
    String,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB

from buildlens.infrastructure.persistence.models import Base


def _base(name: str, *extra: object) -> Table:
    return Table(
        name,
        Base.metadata,
        Column("project_id", Uuid, primary_key=True),
        Column("id", Uuid, primary_key=True),
        Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
        Column("payload", JSONB, nullable=False),
        Column("fingerprint", String(64), nullable=False),
        ForeignKeyConstraint(["project_id"], ["projects.id"]),
        *extra,
    )


def _parent(
    field: str, table: str, name: str | None = None, **options: object
) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["project_id", field],
        [table + ".project_id", table + ".id"],
        name=name,
        **options,
    )


PACKAGES = _base(
    "skill_packages",
    Column("source", Text, nullable=False),
    Column("namespace", Text, nullable=False),
    Column("name", Text, nullable=False),
    Column("current_version", Uuid),
    Column("revision", Integer, nullable=False),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    UniqueConstraint("project_id", "namespace", "name"),
    _parent(
        "current_version", "skill_versions", "fk_skill_packages_current_version", use_alter=True
    ),
)
Index("ix_skill_packages_page", PACKAGES.c.project_id, PACKAGES.c.created_at, PACKAGES.c.id)

VERSIONS = _base(
    "skill_versions",
    Column("package", Uuid, nullable=False),
    Column("version", Text, nullable=False),
    Column("content_digest", String(64), nullable=False),
    Column("closure_digest", String(64), nullable=False),
    Column("source_revision", Text),
    Column("trust_status", Text, nullable=False),
    Column("guidance_only", Boolean, nullable=False),
    Column("previous_version", Uuid),
    Column("revision", Integer, nullable=False),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    _parent("package", "skill_packages"),
    _parent("previous_version", "skill_versions"),
    UniqueConstraint("project_id", "package", "content_digest"),
)
Index("ix_skill_versions_page", VERSIONS.c.project_id, VERSIONS.c.created_at, VERSIONS.c.id)
Index("ix_skill_versions_trust", VERSIONS.c.project_id, VERSIONS.c.trust_status)

DEPENDENCIES = Table(
    "skill_dependencies",
    Base.metadata,
    Column("project_id", Uuid, nullable=False),
    Column("version", Uuid, nullable=False),
    Column("alias", Text, nullable=False),
    Column("dependency_version", Uuid, nullable=False),
    Column("dependency_digest", String(64), nullable=False),
    Column("depth", Integer, nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    PrimaryKeyConstraint("project_id", "version", "alias"),
    ForeignKeyConstraint(["project_id"], ["projects.id"]),
    _parent("version", "skill_versions"),
    _parent("dependency_version", "skill_versions"),
)
Index(
    "ix_skill_dependencies_dependency", DEPENDENCIES.c.project_id, DEPENDENCIES.c.dependency_version
)

TRUST_EVENTS = _base(
    "skill_trust_events",
    Column("version", Uuid, nullable=False),
    Column("decision", Text, nullable=False),
    Column("closure_digest", String(64), nullable=False),
    Column("auth_channel", Text, nullable=False),
    Column("operator_trust", Text, nullable=False),
    _parent("version", "skill_versions"),
)
Index(
    "ix_skill_trust_events_page",
    TRUST_EVENTS.c.project_id,
    TRUST_EVENTS.c.created_at,
    TRUST_EVENTS.c.id,
)
Index(
    "ix_skill_trust_events_version",
    TRUST_EVENTS.c.project_id,
    TRUST_EVENTS.c.version,
    TRUST_EVENTS.c.created_at,
)

SESSIONS = _base(
    "skill_import_sessions",
    Column("request_id", Uuid, nullable=False),
    Column("state", Text, nullable=False),
    Column("expected_total_bytes", Integer, nullable=False),
    Column("expected_digest", String(64), nullable=False),
    Column("received_bytes", Integer, nullable=False),
    Column("next_offset", Integer, nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("committed_version", Uuid),
    Column("rejection_reason", Text),
    Column("revision", Integer, nullable=False),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    _parent("committed_version", "skill_versions"),
    UniqueConstraint("project_id", "request_id"),
)
Index("ix_skill_import_sessions_page", SESSIONS.c.project_id, SESSIONS.c.created_at, SESSIONS.c.id)

CHUNKS = Table(
    "skill_import_chunks",
    Base.metadata,
    Column("project_id", Uuid, nullable=False),
    Column("session", Uuid, nullable=False),
    Column("chunk_offset", Integer, nullable=False),
    Column("length", Integer, nullable=False),
    Column("digest", String(64), nullable=False),
    Column("data", LargeBinary, nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    PrimaryKeyConstraint("project_id", "session", "chunk_offset"),
    ForeignKeyConstraint(["project_id"], ["projects.id"]),
    _parent("session", "skill_import_sessions"),
)

RUNS = _base(
    "skill_runs",
    Column("request_id", Uuid, nullable=False),
    Column("version", Uuid, nullable=False),
    Column("state", Text, nullable=False),
    Column("verification_outcome", Text, nullable=False),
    Column("revision", Integer, nullable=False),
    Column("correlation_id", String(32), nullable=False),
    Column("pending_native_request_id", Uuid),
    Column("steps_executed", Integer, nullable=False),
    Column("loaded_text_bytes", Integer, nullable=False),
    Column("evidence_bytes", Integer, nullable=False),
    Column("provider_calls", Integer, nullable=False),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    _parent("version", "skill_versions"),
    UniqueConstraint("project_id", "request_id"),
)
Index("ix_skill_runs_page", RUNS.c.project_id, RUNS.c.created_at, RUNS.c.id)
Index("ix_skill_runs_state", RUNS.c.project_id, RUNS.c.state, RUNS.c.updated_at)

STEPS = Table(
    "skill_run_steps",
    Base.metadata,
    Column("project_id", Uuid, nullable=False),
    Column("run_id", Uuid, nullable=False),
    Column("ordinal", Integer, nullable=False),
    Column("generation", Integer, nullable=False),
    Column("name", Text, nullable=False),
    Column("operation", Text, nullable=False),
    Column("capability", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column("inputs", JSONB, nullable=False),
    Column("pending_native_request_id", Uuid),
    Column("attempt_ref", Text),
    Column("result_ref", Text),
    Column("output_digest", String(64)),
    Column("loaded_ref_ids", JSONB, nullable=False),
    Column("bytes_loaded", Integer, nullable=False),
    Column("payload", JSONB, nullable=False),
    Column("fingerprint", String(64), nullable=False),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    PrimaryKeyConstraint("project_id", "run_id", "ordinal"),
    ForeignKeyConstraint(["project_id"], ["projects.id"]),
    ForeignKeyConstraint(["project_id", "run_id"], ["skill_runs.project_id", "skill_runs.id"]),
)
Index(
    "ux_skill_run_steps_dispatching",
    STEPS.c.project_id,
    STEPS.c.run_id,
    unique=True,
    postgresql_where=text("status = 'dispatching'"),
)

AUDIT = _base(
    "skill_audit_events",
    Column("action", Text, nullable=False),
    Column("decision", Text, nullable=False),
    Column("subject_id", Uuid),
)
Index("ix_skill_audit_events_page", AUDIT.c.project_id, AUDIT.c.created_at, AUDIT.c.id)
Index("ix_skill_audit_subject", AUDIT.c.project_id, AUDIT.c.subject_id)

REQUESTS = Table(
    "skill_requests",
    Base.metadata,
    Column("project_id", Uuid, primary_key=True),
    Column("request_id", Uuid, primary_key=True),
    Column("operation", Text, primary_key=True),
    Column("content_hash", String(64), nullable=False),
    Column("response", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    ForeignKeyConstraint(["project_id"], ["projects.id"]),
)

TABLES = (
    PACKAGES,
    VERSIONS,
    DEPENDENCIES,
    TRUST_EVENTS,
    SESSIONS,
    CHUNKS,
    RUNS,
    STEPS,
    AUDIT,
    REQUESTS,
)
