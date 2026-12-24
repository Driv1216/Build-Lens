"""Metadata parity for ``0045_background_jobs`` (Stage 39 durable jobs)."""

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    SmallInteger,
    String,
    Table,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from buildlens.infrastructure.persistence.models import Base

_NOW = func.clock_timestamp()

CLASSES = Table(
    "job_classes",
    Base.metadata,
    Column("name", Text, primary_key=True),
    Column("capacity", Integer, nullable=False),
)
JOBS = Table(
    "background_jobs",
    Base.metadata,
    Column("project_id", Uuid, ForeignKey("projects.id"), primary_key=True),
    Column("id", Uuid, primary_key=True),
    Column("seq", BigInteger, Identity(always=True), nullable=False),
    Column("kind", Text, nullable=False),
    Column("contract", Text, nullable=False),
    Column("class", Text, ForeignKey("job_classes.name"), nullable=False),
    Column("payload", JSONB, nullable=False),
    Column("fingerprint", String(64), nullable=False),
    Column("group_id", Uuid),
    Column("group_fingerprint", String(64)),
    Column("state", Text, nullable=False),
    Column("dependency_policy", Text, nullable=False),
    Column("waiting", Integer, nullable=False, server_default=text("0")),
    Column("failed_dependencies", Integer, nullable=False, server_default=text("0")),
    Column("priority", SmallInteger, nullable=False, server_default=text("100")),
    Column("run_at", DateTime(timezone=True), nullable=False, server_default=_NOW),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("attempt", Integer, nullable=False, server_default=text("0")),
    Column("max_attempts", Integer, nullable=False),
    Column("fence", BigInteger, nullable=False, server_default=text("0")),
    Column("worker_id", Uuid),
    Column("lease_until", DateTime(timezone=True)),
    Column("cancel_requested", Boolean, nullable=False, server_default=text("false")),
    Column("result", JSONB),
    Column("error_code", Text),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=_NOW),
    Column("started_at", DateTime(timezone=True)),
    Column("finished_at", DateTime(timezone=True)),
    Index(
        "ix_background_jobs_ready",
        "class",
        "priority",
        "run_at",
        "seq",
        postgresql_where=text("state = 'ready'"),
    ),
    Index(
        "ix_background_jobs_lease",
        "class",
        "lease_until",
        postgresql_where=text("state = 'running'"),
    ),
    Index("ix_background_jobs_page", "project_id", "seq"),
    Index(
        "ix_background_jobs_group",
        "project_id",
        "group_id",
        postgresql_where=text("group_id IS NOT NULL"),
    ),
)
_JOB = ["background_jobs.project_id", "background_jobs.id"]
DEPENDENCIES = Table(
    "background_job_dependencies",
    Base.metadata,
    Column("project_id", Uuid, primary_key=True),
    Column("parent", Uuid, primary_key=True),
    Column("child", Uuid, primary_key=True),
    ForeignKeyConstraint(["project_id", "parent"], _JOB),
    ForeignKeyConstraint(["project_id", "child"], _JOB),
    Index("ix_background_job_dependencies_child", "project_id", "child"),
)
EVENTS = Table(
    "background_job_events",
    Base.metadata,
    Column("project_id", Uuid, primary_key=True),
    Column("job_id", Uuid, primary_key=True),
    Column("sequence", BigInteger, Identity(always=True), primary_key=True),
    Column("kind", Text, nullable=False),
    Column("attempt", Integer, nullable=False),
    Column("payload", JSONB, nullable=False),
    Column("at", DateTime(timezone=True), nullable=False, server_default=_NOW),
    ForeignKeyConstraint(["project_id", "job_id"], _JOB),
)
WORKERS = Table(
    "background_workers",
    Base.metadata,
    Column("id", Uuid, primary_key=True),
    Column("classes", ARRAY(Text), nullable=False),
    Column("version", Text, nullable=False),
    Column("started_at", DateTime(timezone=True), nullable=False, server_default=_NOW),
    Column("seen_at", DateTime(timezone=True), nullable=False, server_default=_NOW),
    Column("draining", Boolean, nullable=False, server_default=text("false")),
    Column("stopped_at", DateTime(timezone=True)),
)
