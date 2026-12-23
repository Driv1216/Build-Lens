"""Metadata parity for ``0044_reviews`` (Stage 37 semantic review and project enforcement).

Every record is project scoped on both sides of each relationship. The SQLAlchemy store in
``reviews.py`` writes through these tables; the raw-SQL migration must match them exactly so
``tests/integration/test_schema.py`` can verify the migrated schema against ``Base.metadata``.
"""

from sqlalchemy import (
    Column,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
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


def _parent(field: str, table: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(["project_id", field], [table + ".project_id", table + ".id"])


def _child(name: str, *extra: object) -> Table:
    return Table(
        name,
        Base.metadata,
        Column("project_id", Uuid, nullable=False),
        Column("review_id", Uuid, nullable=False),
        Column("payload", JSONB, nullable=False),
        Column("fingerprint", String(64), nullable=False),
        ForeignKeyConstraint(["project_id"], ["projects.id"]),
        _parent("review_id", "review_runs"),
        *extra,
    )


def _page(table: Table) -> None:
    Index(f"ix_{table.name}_page", table.c.project_id, table.c.created_at, table.c.id)


RUNS = _base(
    "review_runs",
    Column("request_id", Uuid, nullable=False),
    Column("origin", Text, nullable=False),
    Column("series", Text),
    Column("previous_review", Uuid),
    Column("comparison_digest", String(64), nullable=False),
    Column("state", Text, nullable=False),
    Column("revision", Integer, nullable=False),
    _parent("previous_review", "review_runs"),
    UniqueConstraint("project_id", "request_id"),
)
_page(RUNS)
Index("ix_review_runs_series", RUNS.c.project_id, RUNS.c.series, RUNS.c.created_at)

PATHS = _child(
    "review_paths",
    Column("ordinal", Integer, nullable=False),
    Column("path", Text, nullable=False),
    Column("status", Text, nullable=False),
    PrimaryKeyConstraint("project_id", "review_id", "ordinal"),
)

DECLARATIONS = _child(
    "review_declarations",
    Column("side", Text, nullable=False),
    Column("key", String(64), nullable=False),
    Column("path", Text, nullable=False),
    PrimaryKeyConstraint("project_id", "review_id", "side", "key"),
)

MATCHES = _child(
    "review_matches",
    Column("ordinal", Integer, nullable=False),
    Column("kind", Text, nullable=False),
    PrimaryKeyConstraint("project_id", "review_id", "ordinal"),
)

FINDINGS = _base(
    "review_findings",
    Column("review_id", Uuid, nullable=False),
    Column("cause_fingerprint", String(64), nullable=False),
    Column("rule", Text, nullable=False),
    Column("evidence_class", Text, nullable=False),
    Column("severity", Text, nullable=False),
    _parent("review_id", "review_runs"),
    UniqueConstraint("project_id", "review_id", "cause_fingerprint"),
)
_page(FINDINGS)
Index(
    "ix_review_findings_cause",
    FINDINGS.c.project_id,
    FINDINGS.c.cause_fingerprint,
    FINDINGS.c.created_at,
)

HISTORY = _child(
    "review_history",
    Column("cause_fingerprint", String(64), nullable=False),
    Column("state", Text, nullable=False),
    Column("previous_review", Uuid),
    Column("previous_finding", Uuid),
    Column("finding", Uuid),
    Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    PrimaryKeyConstraint("project_id", "review_id", "cause_fingerprint"),
    _parent("previous_review", "review_runs"),
    _parent("previous_finding", "review_findings"),
    _parent("finding", "review_findings"),
)
Index(
    "ix_review_history_cause",
    HISTORY.c.project_id,
    HISTORY.c.cause_fingerprint,
    HISTORY.c.created_at,
)

POLICIES = _base(
    "review_policies",
    Column("revision", Integer, nullable=False),
    Column("digest", String(64), nullable=False),
    Column("state", Text, nullable=False),
    Column("auth_channel", Text, nullable=False),
    Column("effective_at", DateTime(timezone=True), nullable=False),
    Column("activated_at", DateTime(timezone=True)),
    Column("superseded_at", DateTime(timezone=True)),
    Column("record_revision", Integer, nullable=False),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    UniqueConstraint("project_id", "revision"),
    UniqueConstraint("project_id", "digest"),
)
_page(POLICIES)
Index(
    "ux_review_policies_active",
    POLICIES.c.project_id,
    unique=True,
    postgresql_where=text("state = 'active'"),
)

EXCEPTIONS = _base(
    "review_exceptions",
    Column("policy", Uuid, nullable=False),
    Column("cause_fingerprint", String(64), nullable=False),
    Column("rule", Text, nullable=False),
    Column("state", Text, nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("digest", String(64), nullable=False),
    Column("record_revision", Integer, nullable=False),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    _parent("policy", "review_policies"),
    UniqueConstraint("project_id", "digest"),
)
_page(EXCEPTIONS)
Index(
    "ix_review_exceptions_policy", EXCEPTIONS.c.project_id, EXCEPTIONS.c.policy, EXCEPTIONS.c.state
)

PUBLICATIONS = _base(
    "review_publications",
    Column("request_id", Uuid, nullable=False),
    Column("review_id", Uuid, nullable=False),
    Column("policy", Uuid, nullable=False),
    Column("commit_sha", String(40), nullable=False),
    Column("state", Text, nullable=False),
    Column("external_attempt", Uuid),
    Column("revision", Integer, nullable=False),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    _parent("review_id", "review_runs"),
    _parent("policy", "review_policies"),
    UniqueConstraint("project_id", "request_id"),
)
_page(PUBLICATIONS)
Index(
    "ix_review_publications_review",
    PUBLICATIONS.c.project_id,
    PUBLICATIONS.c.review_id,
    PUBLICATIONS.c.created_at,
)

AUDIT = _base(
    "review_audit_events",
    Column("action", Text, nullable=False),
    Column("decision", Text, nullable=False),
    Column("subject_id", Uuid),
)
_page(AUDIT)
Index("ix_review_audit_subject", AUDIT.c.project_id, AUDIT.c.subject_id)

REQUESTS = Table(
    "review_requests",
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
    RUNS,
    PATHS,
    DECLARATIONS,
    MATCHES,
    FINDINGS,
    HISTORY,
    POLICIES,
    EXCEPTIONS,
    PUBLICATIONS,
    AUDIT,
    REQUESTS,
)
