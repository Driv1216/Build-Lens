"""Saved conversations: a list of messages, each pointing at the record it started.

These routes store and read. Asking, investigating, planning and building keep their own routes,
approvals and limits, so a conversation can never start work or approve anything by itself.
"""

from __future__ import annotations

from typing import Literal, Self, cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy.orm import Session, sessionmaker

from buildlens.api.ask_routes import AskResponse
from buildlens.api.dependencies import get_session_factory
from buildlens.api.planning_routes import _error, _run
from buildlens.application.tools import ToolError
from buildlens.domain.tools import Json
from buildlens.infrastructure.persistence.chats import Chats

Mode = Literal[
    "auto", "ask", "explain", "investigate", "impact", "plan", "build", "debug", "review"
]
Kind = Literal["ask", "investigation", "impact", "plan", "build", "review"]
MAX_BODY = 1_048_576
Record = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,128}$")


class _Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Say(_Contract):
    chat: UUID
    turn: UUID
    message: str = Field(min_length=1, max_length=32_768)
    mode: Mode = "auto"
    kind: Kind
    record: str | None = Record
    detail: Json | None = None

    @model_validator(mode="after")
    def written(self) -> Self:
        if not self.message.strip():
            raise ValueError("A message needs text.")
        return self


class Result(_Contract):
    record: str | None = Record
    detail: Json | None = None


class Rename(_Contract):
    title: str = Field(min_length=1, max_length=200)


class Empty(_Contract):
    pass


def _chats(sessions: sessionmaker[Session] = Depends(get_session_factory)) -> Chats:
    return Chats(sessions)


def _limit(request: Request) -> None:
    if int(request.headers.get("content-length") or 0) > MAX_BODY:
        raise HTTPException(413, {"code": "CHAT_BODY_LIMIT", "message": "Too much to save."})


router = APIRouter(
    prefix="/api/v1/projects/{project_id}/chats", tags=["chats"], dependencies=[Depends(_limit)]
)


@router.get("")
async def chats(project_id: UUID, store: Chats = Depends(_chats)) -> list[Json]:
    return cast(list[Json], await _run(lambda: store.list(project_id)))


@router.get("/{chat}")
async def chat(project_id: UUID, chat: UUID, store: Chats = Depends(_chats)) -> Json:
    return await _run(lambda: store.get(project_id, chat))


@router.post("")
async def say(project_id: UUID, body: Say, store: Chats = Depends(_chats)) -> Json:
    values = body.model_dump(exclude={"chat", "turn"})
    if body.kind == "ask" and body.detail is not None:
        raise _error(ToolError("CHAT_ANSWER_BEFORE_QUESTION", "invalid"))
    return await _run(lambda: store.say(project_id, body.chat, body.turn, values))


@router.post("/{chat}/turns/{turn}/result")
async def result(
    project_id: UUID, chat: UUID, turn: UUID, body: Result, store: Chats = Depends(_chats)
) -> Json:
    def save() -> Json:
        known = next(
            (item for item in store.get(project_id, chat)["turns"] if item["id"] == str(turn)), None
        )
        if known is None:
            raise ToolError("CHAT_TURN_NOT_FOUND")
        if known["kind"] == "ask" and body.detail is not None:
            _answer(project_id, body.detail)
        return store.result(project_id, chat, turn, body.record, body.detail)

    return await _run(save)


def _answer(project: UUID, detail: Json) -> None:
    """Only a complete answer in the Ask format is kept, and only for its own project."""
    try:
        answer = AskResponse.model_validate(detail)
    except ValidationError:
        raise ToolError("CHAT_ANSWER_INVALID", "invalid") from None
    if any(item.project_id != project for item in answer.evidence):
        raise ToolError("CHAT_ANSWER_INVALID", "invalid")


@router.post("/{chat}/rename")
async def rename(
    project_id: UUID, chat: UUID, body: Rename, store: Chats = Depends(_chats)
) -> Json:
    return await _run(lambda: store.rename(project_id, chat, body.title))


@router.post("/{chat}/delete")
async def delete(project_id: UUID, chat: UUID, body: Empty, store: Chats = Depends(_chats)) -> Json:
    await _run(lambda: store.delete(project_id, chat))
    return {"deleted": str(chat)}
