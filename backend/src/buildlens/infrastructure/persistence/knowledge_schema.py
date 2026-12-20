"""Native records stay authoritative. These indexes and immutable projections are project scoped."""

from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    ForeignKeyConstraint,
    Index,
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


def parent(field: str, table: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(["project_id", field], [table + ".project_id", table + ".id"])


def record(name: str, *extra: object) -> Table:
    table = Table(
        name,
        Base.metadata,
        Column("project_id", Uuid, primary_key=True),
        Column("id", Uuid, primary_key=True),
        Column("payload", JSONB, nullable=False),
        Column("fingerprint", String(64), nullable=False),
        Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
        ForeignKeyConstraint(["project_id"], ["projects.id"]),
        *extra,
    )
    Index("ix_" + name + "_page", table.c.project_id, table.c.created_at, table.c.id)
    return table


def key(name: str) -> Column[object]:
    return Column(name, Uuid, nullable=False)


def field(name: str) -> Column[object]:
    return Column(name, Text, nullable=False)


REFS = record("knowledge_references", field("kind"), field("native_key"))
Index("ix_knowledge_native", REFS.c.project_id, REFS.c.kind, REFS.c.native_key)
CLAIMS = record("engineering_claims", field("subject"), field("origin"))
Index("ix_claim_subject", CLAIMS.c.project_id, CLAIMS.c.subject)
ASSESS = record("claim_assessments", key("claim"), parent("claim", CLAIMS.name))
Index("ix_assessment_head", ASSESS.c.project_id, ASSESS.c.claim, ASSESS.c.created_at)
LINKS = record(
    "claim_evidence_links",
    key("assessment"),
    key("reference"),
    field("role"),
    parent("assessment", ASSESS.name),
    parent("reference", REFS.name),
)
RELATIONS = record(
    "claim_relations",
    key("ancestor"),
    key("child"),
    parent("ancestor", CLAIMS.name),
    parent("child", CLAIMS.name),
)
DEPS = record("knowledge_dependencies", key("consumer"), field("dependency"))
Index("ix_dependency_reverse", DEPS.c.project_id, DEPS.c.dependency)
Index("ix_dependency_forward", DEPS.c.project_id, DEPS.c.consumer)
ATTEMPTS = record("knowledge_generation_attempts", field("phase"))


def strategy(name: str) -> Table:
    return record(
        name,
        key("plan"),
        key("revision"),
        field("strategy"),
        ForeignKeyConstraint(
            ["project_id", "plan", "revision"],
            ["engineering_plan_revisions." + s for s in ("project_id", "plan_id", "id")],
        ),
    )


APPROVALS = strategy("strategy_approvals")
EXCEPTIONS = strategy("claim_exceptions")
AUTH = Table(
    "strategy_authority_state",
    Base.metadata,
    Column("project_id", Uuid, primary_key=True),
    Column("plan", Uuid, primary_key=True),
    Column("revision", Uuid, primary_key=True),
    Column("strategy", Text, primary_key=True),
    key("approval"),
    Column("generation", BigInteger, nullable=False),
    parent("approval", APPROVALS.name),
    ForeignKeyConstraint(
        ["project_id", "plan", "revision"],
        ["engineering_plan_revisions." + s for s in ("project_id", "plan_id", "id")],
    ),
)
MEMORY = record("memory_entries", key("head"), field("category"), field("visibility"))
VERSIONS = record(
    "memory_revisions",
    key("entry"),
    parent("entry", MEMORY.name),
    Column("generation", BigInteger, nullable=False),
    UniqueConstraint("project_id", "entry", "generation"),
)
MEMLINKS = record(
    "memory_relations",
    key("source"),
    key("target"),
    parent("source", VERSIONS.name),
    parent("target", VERSIONS.name),
)
SEARCH = Table(
    "memory_search_entries",
    Base.metadata,
    Column("project_id", Uuid, primary_key=True),
    Column("id", Uuid, primary_key=True),
    field("body"),
    field("anchor"),
    parent("id", VERSIONS.name),
)
Index("ix_memory_anchor", SEARCH.c.project_id, SEARCH.c.anchor)
Index(
    "ix_memory_lexical",
    func.to_tsvector(text("'simple'::regconfig"), SEARCH.c.body),
    postgresql_using="gin",
)
PROGRESS = record("knowledge_projection_progress", field("stream"))
MANIFESTS = record("learning_manifests", field("root"))
EXPLANATIONS = record("learning_explanations", key("manifest"), parent("manifest", MANIFESTS.name))
