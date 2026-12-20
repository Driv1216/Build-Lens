"""Metadata parity for the raw-SQL multimodal and visual migrations (0038-0041).

Every record is project scoped on both sides of each relationship. `media.py` and
`visual.py` keep writing through text SQL; these declarations exist so the migrated
schema is verified against `Base.metadata`.
"""

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)

from buildlens.infrastructure.persistence.builds import RUNS as BUILD_RUNS
from buildlens.infrastructure.persistence.knowledge_schema import field, key, parent, record
from buildlens.infrastructure.persistence.models import Base, Vector
from buildlens.infrastructure.persistence.observability_schema import DATASETS

REVISIONS = record(
    "media_revisions",
    Column("state", Text, nullable=False),
    Column("parent", Uuid),
    Column("staged", LargeBinary),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    CheckConstraint(
        "state IN ('reserved','staged','validated','stored','published','available','abandoned')"
    ),
    parent("parent", "media_revisions"),
)

BLOBS = Table(
    "media_blobs",
    Base.metadata,
    Column("project_id", Uuid, primary_key=True),
    Column("id", Uuid, primary_key=True),
    Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    key("revision"),
    Column("page", Integer, nullable=False),
    field("sha"),
    Column("content", LargeBinary, nullable=False),
    CheckConstraint("page BETWEEN 0 AND 16"),
    ForeignKeyConstraint(["project_id"], ["projects.id"]),
    parent("revision", REVISIONS.name),
    UniqueConstraint("project_id", "revision", "page"),
)
Index("ix_media_blobs_page", BLOBS.c.project_id, BLOBS.c.created_at, BLOBS.c.id)


def revision_record(name: str, *extra: object) -> Table:
    return record(name, key("revision"), parent("revision", REVISIONS.name), *extra)


EXTRACTIONS = revision_record("media_extractions", UniqueConstraint("project_id", "revision"))
EVENTS = revision_record("media_events")
REGIONS = revision_record(
    "media_regions",
    Column("embedding", Vector()),
    field("encoder"),
    UniqueConstraint("project_id", "revision", "fingerprint", "encoder"),
)
RELATIONSHIPS = revision_record("media_relationships")
INTERPRETATIONS = revision_record("media_interpretations")

REFERENCES = revision_record("visual_references", Column("revoked_at", DateTime(timezone=True)))
OBSERVATIONS = record(
    "visual_observations",
    key("run"),
    Column("capture", LargeBinary, nullable=False),
    ForeignKeyConstraint(["project_id", "run"], [BUILD_RUNS.c.project_id, BUILD_RUNS.c.id]),
)
FINDINGS = record("visual_findings", key("observation"), parent("observation", OBSERVATIONS.name))
COVERAGE = record(
    "visual_coverage",
    key("plan"),
    key("revision"),
    ForeignKeyConstraint(
        ["project_id", "plan", "revision"],
        [
            "engineering_plan_revisions.project_id",
            "engineering_plan_revisions.plan_id",
            "engineering_plan_revisions.id",
        ],
    ),
    UniqueConstraint("project_id", "plan", "revision"),
)
MEASUREMENTS = record(
    "visual_measurements", key("observation"), parent("observation", OBSERVATIONS.name)
)
GROUPS = record(
    "evaluation_media_groups",
    field("identity_digest"),
    field("split"),
    key("dataset"),
    ForeignKeyConstraint(["project_id", "dataset"], [DATASETS.c.project_id, DATASETS.c.id]),
    UniqueConstraint("project_id", "identity_digest", "dataset"),
)

# Record kinds that `media.put` may write (blobs and regions have dedicated writers).
PUT_TABLES = frozenset(
    table.name
    for table in (
        REVISIONS,
        EXTRACTIONS,
        EVENTS,
        RELATIONSHIPS,
        INTERPRETATIONS,
        REFERENCES,
        COVERAGE,
        OBSERVATIONS,
        MEASUREMENTS,
        FINDINGS,
        GROUPS,
    )
)
