"""Metadata parity for ``0042_external`` (Stage 35 governed integrations).

Every record is project scoped on both sides of each relationship. The SQLAlchemy store in
``external.py`` writes through these tables; the raw-SQL migration must match them exactly so
``tests/integration/test_schema.py`` can verify the migrated schema against ``Base.metadata``.
"""

from sqlalchemy import (
    Column,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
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

UNRESOLVED = (
    "state IN ('admitted','dispatching','delivery_unknown') "
    "AND reconciliation NOT IN ('confirmed_delivered','confirmed_not_delivered')"
)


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


CONNECTIONS = _base(
    "external_connections",
    Column("provider", Text, nullable=False),
    Column("origin", Text, nullable=False),
    Column("resource", Text, nullable=False),
    Column("tenant", Text, nullable=False),
    Column("subject", Text),
    Column("credential_ref", Text),
    Column("grant_generation", Integer, nullable=False),
    Column("status", Text, nullable=False),
    Column("revision", Integer, nullable=False),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    Column("revoked_at", DateTime(timezone=True)),
)
Index(
    "ix_external_connections_page",
    CONNECTIONS.c.project_id,
    CONNECTIONS.c.created_at,
    CONNECTIONS.c.id,
)
Index(
    "ix_external_connections_subject",
    CONNECTIONS.c.project_id,
    CONNECTIONS.c.subject,
    CONNECTIONS.c.grant_generation,
)
Index(
    "ux_external_connections_source",
    CONNECTIONS.c.project_id,
    CONNECTIONS.c.provider,
    CONNECTIONS.c.origin,
    CONNECTIONS.c.resource,
    CONNECTIONS.c.tenant,
    unique=True,
    postgresql_where=text("status <> 'revoked'"),
)

CATALOG = _base(
    "external_catalog_entries",
    Column("connection", Uuid, nullable=False),
    Column("grant_generation", Integer, nullable=False),
    Column("namespace", String(64), nullable=False),
    Column("kind", Text, nullable=False),
    Column("name", Text, nullable=False),
    Column("entry_digest", String(64), nullable=False),
    Column("review_status", Text, nullable=False),
    Column("reviewed_at", DateTime(timezone=True)),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("superseded_at", DateTime(timezone=True)),
    _parent("connection", "external_connections"),
)
Index("ix_external_catalog_entries_page", CATALOG.c.project_id, CATALOG.c.created_at, CATALOG.c.id)
Index(
    "ix_external_catalog_generation",
    CATALOG.c.project_id,
    CATALOG.c.connection,
    CATALOG.c.grant_generation,
)
Index(
    "ux_external_catalog_current",
    CATALOG.c.project_id,
    CATALOG.c.connection,
    CATALOG.c.grant_generation,
    CATALOG.c.kind,
    CATALOG.c.name,
    unique=True,
    postgresql_where=text("superseded_at IS NULL"),
)

CI_PROFILES = _base(
    "external_ci_profiles",
    Column("connection", Uuid, nullable=False),
    Column("profile_digest", String(64), nullable=False),
    Column("review_status", Text, nullable=False),
    Column("revision", Integer, nullable=False),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    _parent("connection", "external_connections"),
)
Index(
    "ix_external_ci_profiles_page",
    CI_PROFILES.c.project_id,
    CI_PROFILES.c.created_at,
    CI_PROFILES.c.id,
)

PREVIEWS = _base(
    "external_previews",
    Column("connection", Uuid, nullable=False),
    Column("request_id", Uuid, nullable=False),
    Column("session_digest", String(64), nullable=False),
    Column("target_key", String(64), nullable=False),
    Column("grant_generation", Integer, nullable=False),
    Column("ci_profile", Uuid),
    Column("preview_digest", String(64), nullable=False),
    Column("state", Text, nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    _parent("connection", "external_connections"),
    _parent("ci_profile", "external_ci_profiles"),
    UniqueConstraint("project_id", "request_id"),
)
Index("ix_external_previews_page", PREVIEWS.c.project_id, PREVIEWS.c.created_at, PREVIEWS.c.id)

APPROVALS = _base(
    "external_approvals",
    Column("preview", Uuid, nullable=False),
    Column("auth_channel", Text, nullable=False),
    Column("session_digest", String(64), nullable=False),
    Column("consumed_at", DateTime(timezone=True)),
    _parent("preview", "external_previews"),
    UniqueConstraint("project_id", "preview"),
)
Index("ix_external_approvals_page", APPROVALS.c.project_id, APPROVALS.c.created_at, APPROVALS.c.id)

ATTEMPTS = _base(
    "external_attempts",
    Column("approval", Uuid, nullable=False),
    Column("preview", Uuid, nullable=False),
    Column("connection", Uuid, nullable=False),
    Column("operation", Text, nullable=False),
    Column("target_key", Text, nullable=False),
    Column("state", Text, nullable=False),
    Column("reconciliation", Text, nullable=False),
    Column("permit_digest", String(64)),
    Column("permit_nonce_digest", String(64)),
    Column("revision", Integer, nullable=False),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    _parent("approval", "external_approvals"),
    _parent("preview", "external_previews"),
    _parent("connection", "external_connections"),
    UniqueConstraint("project_id", "approval"),
)
Index("ix_external_attempts_page", ATTEMPTS.c.project_id, ATTEMPTS.c.created_at, ATTEMPTS.c.id)
Index(
    "ix_external_attempts_unresolved",
    ATTEMPTS.c.project_id,
    ATTEMPTS.c.state,
    ATTEMPTS.c.updated_at,
    postgresql_where=text(UNRESOLVED),
)
Index(
    "ux_external_attempts_target",
    ATTEMPTS.c.project_id,
    ATTEMPTS.c.target_key,
    unique=True,
    postgresql_where=text(UNRESOLVED),
)

OBSERVATIONS = _base(
    "external_observations",
    Column("attempt", Uuid, nullable=False),
    _parent("attempt", "external_attempts"),
    UniqueConstraint("project_id", "attempt"),
)
Index(
    "ix_external_observations_page",
    OBSERVATIONS.c.project_id,
    OBSERVATIONS.c.created_at,
    OBSERVATIONS.c.id,
)

RECONCILIATIONS = _base(
    "external_reconciliations",
    Column("attempt", Uuid, nullable=False),
    Column("outcome", Text, nullable=False),
    _parent("attempt", "external_attempts"),
)
Index(
    "ix_external_reconciliations_page",
    RECONCILIATIONS.c.project_id,
    RECONCILIATIONS.c.created_at,
    RECONCILIATIONS.c.id,
)
Index(
    "ix_external_reconciliations_attempt",
    RECONCILIATIONS.c.project_id,
    RECONCILIATIONS.c.attempt,
    RECONCILIATIONS.c.created_at,
)

AUDIT = _base(
    "external_audit_events",
    Column("action", Text, nullable=False),
    Column("decision", Text, nullable=False),
    Column("subject_id", Uuid),
)
Index("ix_external_audit_events_page", AUDIT.c.project_id, AUDIT.c.created_at, AUDIT.c.id)
Index("ix_external_audit_subject", AUDIT.c.project_id, AUDIT.c.subject_id)

REQUESTS = Table(
    "external_requests",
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
    CONNECTIONS,
    CATALOG,
    CI_PROFILES,
    PREVIEWS,
    APPROVALS,
    ATTEMPTS,
    OBSERVATIONS,
    RECONCILIATIONS,
    AUDIT,
    REQUESTS,
)
