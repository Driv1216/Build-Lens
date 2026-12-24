"""Metadata parity for ``0047_model_routing`` (Stage 34).

Catalog revisions, attestations and the Ask route are installation wide. Everything else is
project scoped. Rows are append-only; only a policy's state and an attestation's revocation move.
"""

from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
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


def _record(name: str, *extra: object) -> Table:
    return Table(
        name,
        Base.metadata,
        Column("id", Uuid, primary_key=True),
        Column(
            "created_at",
            DateTime(timezone=True),
            server_default=func.clock_timestamp(),
            nullable=False,
        ),
        Column("payload", JSONB, nullable=False),
        Column("fingerprint", String(64), nullable=False),
        *extra,
    )


CATALOGS = _record(
    "model_catalog_revisions",
    Column("revision", Integer, nullable=False),
    Column("digest", String(64), nullable=False),
    Column("author", Text, nullable=False),
    UniqueConstraint("revision"),
    UniqueConstraint("digest"),
)

POLICIES = _record(
    "routing_policies",
    Column("project_id", Uuid, ForeignKey("projects.id"), nullable=False),
    Column("revision", Integer, nullable=False),
    Column("catalog_id", Uuid, ForeignKey("model_catalog_revisions.id"), nullable=False),
    Column("digest", String(64), nullable=False),
    Column("state", Text, nullable=False),
    UniqueConstraint("project_id", "revision"),
)
for _state in ("active", "shadow"):
    Index(
        f"ux_routing_policies_{_state}",
        POLICIES.c.project_id,
        unique=True,
        postgresql_where=text(f"state = '{_state}'"),
    )

ATTESTATIONS = _record(
    "model_attestations",
    Column("model_key", Text, nullable=False),
    Column("catalog_id", Uuid, ForeignKey("model_catalog_revisions.id"), nullable=False),
    Column("weights_digest", Text, nullable=False),
    Column("revoked_at", DateTime(timezone=True)),
)
Index("ix_model_attestations_catalog", ATTESTATIONS.c.catalog_id, ATTESTATIONS.c.model_key)

EVIDENCE = _record(
    "routing_evidence",
    Column("project_id", Uuid, ForeignKey("projects.id"), nullable=False),
    Column("model_key", Text, nullable=False),
    Column("task", Text, nullable=False),
    Column("contract_digest", String(64), nullable=False),
    Column("experiment_id", Uuid, nullable=False),
    Column("status", Text, nullable=False),
    ForeignKeyConstraint(
        ["project_id", "experiment_id"],
        ["evaluation_experiments.project_id", "evaluation_experiments.id"],
    ),
    UniqueConstraint("project_id", "experiment_id"),
)

DECISIONS = _record(
    "routing_decisions",
    Column("project_id", Uuid, ForeignKey("projects.id")),
    Column("task", Text, nullable=False),
    Column("selected", Text),
    Column("catalog_digest", String(64), nullable=False),
    Column("policy_digest", String(64)),
    Column("config_digest", String(64)),
    Column("subject", Uuid),
    Column("shadow_of", Uuid, ForeignKey("routing_decisions.id")),
)
Index(
    "ix_routing_decisions_task",
    DECISIONS.c.project_id,
    DECISIONS.c.task,
    DECISIONS.c.created_at,
)
Index("ix_routing_decisions_subject", DECISIONS.c.subject)
Index("ix_routing_decisions_shadow", DECISIONS.c.shadow_of)

USAGE = _record(
    "routing_usage",
    Column("decision_id", Uuid, ForeignKey("routing_decisions.id"), nullable=False),
    Column("outcome", Text, nullable=False),
)
Index("ix_routing_usage_decision", USAGE.c.decision_id)
