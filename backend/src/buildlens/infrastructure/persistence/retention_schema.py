"""Append-only storage maintenance ledger."""

from sqlalchemy import Column, DateTime, ForeignKey, String, Table, func
from sqlalchemy.dialects.postgresql import JSONB

from buildlens.infrastructure.persistence.models import Base

PLANS = Table(
    "retention_plans",
    Base.metadata,
    Column("digest", String(64), primary_key=True),
    Column("payload", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

TOMBSTONES = Table(
    "retention_tombstones",
    Base.metadata,
    Column("digest", String(64), ForeignKey(PLANS.c.digest), primary_key=True),
    Column("payload", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)
