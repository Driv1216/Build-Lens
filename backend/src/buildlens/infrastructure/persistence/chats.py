"""Saved conversations. A message points at a stored record; it never becomes evidence itself."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping, delete, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.orm import Session, sessionmaker

from buildlens.application.tools import ToolError, screen_output
from buildlens.domain.tools import Json
from buildlens.infrastructure.persistence.chats_schema import CHATS, TURNS
from buildlens.infrastructure.persistence.models import ProjectRecord

LISTED = 100
TURN_LIMIT = 200


def _chat(row: RowMapping) -> Json:
    return {
        "id": str(row["id"]),
        "title": row["title"],
        "created_at": row["created_at"].isoformat(),
        "updated_at": row["updated_at"].isoformat(),
    }


def _turn(row: RowMapping) -> Json:
    return {
        "id": str(row["id"]),
        "message": row["message"],
        "mode": row["mode"],
        "kind": row["kind"],
        "record": row["record"],
        "detail": row["detail"],
        "created_at": row["created_at"].isoformat(),
    }


class Chats:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    @staticmethod
    def _locked(session: Session, project: UUID, chat: UUID) -> RowMapping:
        row = (
            session.execute(
                select(CHATS)
                .where(CHATS.c.project_id == project, CHATS.c.id == chat)
                .with_for_update()
            )
            .mappings()
            .first()
        )
        if row is None:
            raise ToolError("CHAT_NOT_FOUND")
        return row

    @staticmethod
    def _turns(session: Session, project: UUID, chat: UUID) -> list[Json]:
        rows = session.execute(
            select(TURNS)
            .where(TURNS.c.project_id == project, TURNS.c.chat_id == chat)
            .order_by(TURNS.c.position)
        ).mappings()
        return [_turn(row) for row in rows]

    def list(self, project: UUID) -> list[Json]:
        """Newest first, with the records each conversation started but not the stored answers."""
        with self.sessions() as session:
            chats = (
                session.execute(
                    select(CHATS)
                    .where(CHATS.c.project_id == project)
                    .order_by(CHATS.c.updated_at.desc(), CHATS.c.id)
                    .limit(LISTED)
                )
                .mappings()
                .all()
            )
            records: dict[UUID, list[Json]] = {row["id"]: [] for row in chats}
            for turn in session.execute(
                select(TURNS.c.chat_id, TURNS.c.kind, TURNS.c.record)
                .where(TURNS.c.project_id == project, TURNS.c.chat_id.in_(records))
                .order_by(TURNS.c.chat_id, TURNS.c.position)
            ):
                records[turn.chat_id].append({"kind": turn.kind, "record": turn.record})
            return [{**_chat(row), "turns": records[row["id"]]} for row in chats]

    def get(self, project: UUID, chat: UUID) -> Json:
        with self.sessions() as session:
            row = (
                session.execute(
                    select(CHATS).where(CHATS.c.project_id == project, CHATS.c.id == chat)
                )
                .mappings()
                .first()
            )
            if row is None:
                raise ToolError("CHAT_NOT_FOUND")
            return {**_chat(row), "turns": self._turns(session, project, chat)}

    def say(self, project: UUID, chat: UUID, turn: UUID, values: dict[str, Any]) -> Json:
        """Append a message, and start the conversation with it. Repeating the same ids is safe."""
        message = values["message"].strip()
        screen_output(message)
        with self.sessions.begin() as session:
            if session.get(ProjectRecord, project) is None:
                raise ToolError("PROJECT_NOT_FOUND")
            title = " ".join(message.split())
            session.execute(
                upsert(CHATS)
                .values(
                    project_id=project,
                    id=chat,
                    title=title if len(title) <= 80 else title[:79].rstrip() + "…",
                )
                .on_conflict_do_nothing()
            )
            row = self._locked(session, project, chat)
            known = session.scalar(
                select(TURNS.c.id).where(
                    TURNS.c.project_id == project, TURNS.c.chat_id == chat, TURNS.c.id == turn
                )
            )
            if known is None:
                position = 1 + (
                    session.scalar(
                        select(func.max(TURNS.c.position)).where(
                            TURNS.c.project_id == project, TURNS.c.chat_id == chat
                        )
                    )
                    or 0
                )
                if position > TURN_LIMIT:
                    raise ToolError("CHAT_TURN_LIMIT", "conflict")
                session.execute(
                    insert(TURNS).values(
                        project_id=project,
                        chat_id=chat,
                        position=position,
                        id=turn,
                        **{**values, "message": message},
                    )
                )
                self._touch(session, project, chat)
            return {**_chat(row), "turns": self._turns(session, project, chat)}

    def result(
        self, project: UUID, chat: UUID, turn: UUID, record: str | None, detail: Json | None
    ) -> Json:
        """Attach what a message started. A record is never replaced by a different one."""
        with self.sessions.begin() as session:
            self._locked(session, project, chat)
            mine = (TURNS.c.project_id == project, TURNS.c.chat_id == chat, TURNS.c.id == turn)
            row = session.execute(select(TURNS).where(*mine)).mappings().first()
            if row is None:
                raise ToolError("CHAT_TURN_NOT_FOUND")
            if row["record"] is not None and record is not None and row["record"] != record:
                raise ToolError("CHAT_RECORD_CONFLICT", "conflict")
            values = {
                key: value
                for key, value in (("record", record), ("detail", detail))
                if value is not None
            }
            if values:
                session.execute(update(TURNS).where(*mine).values(**values))
                self._touch(session, project, chat)
            return _turn(session.execute(select(TURNS).where(*mine)).mappings().one())

    def rename(self, project: UUID, chat: UUID, title: str) -> Json:
        title = " ".join(title.split())
        if not title:
            raise ToolError("CHAT_TITLE_EMPTY", "invalid")
        screen_output(title)
        with self.sessions.begin() as session:
            self._locked(session, project, chat)
            session.execute(
                update(CHATS)
                .where(CHATS.c.project_id == project, CHATS.c.id == chat)
                .values(title=title)
            )
            return _chat(self._locked(session, project, chat))

    def delete(self, project: UUID, chat: UUID) -> None:
        """Remove the conversation. Investigations, plans and builds it started are kept."""
        with self.sessions.begin() as session:
            self._locked(session, project, chat)
            session.execute(delete(CHATS).where(CHATS.c.project_id == project, CHATS.c.id == chat))

    @staticmethod
    def _touch(session: Session, project: UUID, chat: UUID) -> None:
        session.execute(
            update(CHATS)
            .where(CHATS.c.project_id == project, CHATS.c.id == chat)
            .values(updated_at=func.clock_timestamp())
        )
