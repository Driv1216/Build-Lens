"""Request contracts for Milestone G Stage 36 skill routes. Unknown fields are rejected."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, JsonValue

from buildlens.domain.external import ExternalError
from buildlens.domain.skills import (
    DEFAULT_SKILL_DIRECTORY,
    SKILL_IMPORT_BUDGET,
    StepLink,
    safe_package_path,
)

_DIGEST = r"^[0-9a-f]{64}$"


def _directory(value: str) -> str:
    try:
        safe_package_path(value.rstrip("/"))
    except ExternalError:
        raise ValueError("A relative canonical directory is required") from None
    return value


SafeDirectory = Annotated[
    str,
    Field(min_length=1, max_length=512, pattern=r"^[A-Za-z0-9._/-]+$"),
    AfterValidator(_directory),
]
CHUNK_TEXT_LIMIT = -(-SKILL_IMPORT_BUDGET.chunk_bytes // 3) * 4
"""Base64 length of one maximal chunk."""


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class UploadOpen(Body):
    request_id: UUID
    expected_total_bytes: int = Field(ge=1, le=SKILL_IMPORT_BUDGET.aggregate_bytes)
    expected_digest: str = Field(pattern=_DIGEST)
    publisher_claim: str | None = Field(default=None, max_length=200)


class UploadChunk(Body):
    request_id: UUID
    offset: int = Field(ge=0, lt=SKILL_IMPORT_BUDGET.aggregate_bytes)
    data: str = Field(min_length=4, max_length=CHUNK_TEXT_LIMIT, pattern=r"^[A-Za-z0-9+/]+={0,2}$")
    expected_revision: int = Field(ge=1)


class UploadCommit(Body):
    request_id: UUID
    expected_revision: int = Field(ge=1)


class GithubImport(Body):
    request_id: UUID
    root: SafeDirectory
    attempts: list[UUID] = Field(min_length=1, max_length=SKILL_IMPORT_BUDGET.max_files + 32)
    publisher_claim: str | None = Field(default=None, max_length=200)


class ProjectImport(Body):
    request_id: UUID
    snapshot: UUID
    directory: SafeDirectory = DEFAULT_SKILL_DIRECTORY


class Trust(Body):
    request_id: UUID
    decision: Literal["approved", "guidance_only", "rejected", "rolled_back"]
    closure_digest: str = Field(pattern=_DIGEST)
    expected_revision: int = Field(ge=1)
    note: str | None = Field(default=None, max_length=400)


class Revoke(Body):
    request_id: UUID
    closure_digest: str = Field(pattern=_DIGEST)
    expected_revision: int = Field(ge=1)
    note: str | None = Field(default=None, max_length=400)


class PlanRef(Body):
    plan: UUID
    revision: UUID
    strategy: str = Field(min_length=1, max_length=120)


class RunCreate(Body):
    request_id: UUID
    version: UUID
    closure_digest: str = Field(pattern=_DIGEST)
    snapshot: UUID
    snapshots: list[UUID] = Field(default_factory=list, max_length=2)
    inputs: dict[str, JsonValue] = Field(default_factory=dict, max_length=16)
    plan: PlanRef | None = None


class Advance(Body):
    request_id: UUID
    expected_revision: int = Field(ge=1)
    link: StepLink | None = None


class Cancel(Body):
    request_id: UUID
    expected_revision: int = Field(ge=1)
