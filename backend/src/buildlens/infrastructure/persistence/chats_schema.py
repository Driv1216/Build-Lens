"""Metadata parity for ``0054_chats`` (saved conversations)."""

from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB

from buildlens.infrastructure.persistence.models import Base

_NOW = func.clock_timestamp()

CHATS = Table(
    "chats",
    Base.metadata,
    Column("project_id", Uuid, ForeignKey("projects.id"), primary_key=True),
    Column("id", Uuid, primary_key=True),
    Column("title", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=_NOW),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=_NOW),
)
Index("ix_chats_recent", CHATS.c.project_id, CHATS.c.updated_at.desc(), CHATS.c.id)
TURNS = Table(
    "chat_turns",
    Base.metadata,
    Column("project_id", Uuid, primary_key=True),
    Column("chat_id", Uuid, primary_key=True),
    Column("position", Integer, primary_key=True, autoincrement=False),
    Column("id", Uuid, nullable=False),
    Column("message", Text, nullable=False),
    Column("mode", Text, nullable=False),
    Column("kind", Text, nullable=False),
    Column("record", Text),
    Column("detail", JSONB(none_as_null=True)),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=_NOW),
    UniqueConstraint("project_id", "chat_id", "id", name="uq_chat_turns_id"),
    ForeignKeyConstraint(
        ["project_id", "chat_id"],
        ["chats.project_id", "chats.id"],
        name="fk_chat_turns_chat",
        ondelete="CASCADE",
    ),
)
