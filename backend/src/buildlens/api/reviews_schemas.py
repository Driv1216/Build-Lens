"""Request contracts for Milestone G Stage 37 review routes. Unknown fields are rejected."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from buildlens.domain.reviews import ComparisonOrigin

_DIGEST = r"^[0-9a-f]{64}$"
_SERIES = r"^[a-z0-9][a-z0-9:._/-]{0,199}$"


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ReviewCreate(Body):
    """Freeze one comparison and analyze one bounded slice. ``cursor`` continues the next
    slice of the same frozen comparison; a moved authority makes it stale."""

    request_id: UUID
    origin: ComparisonOrigin
    series: str | None = Field(default=None, pattern=_SERIES)
    matcher_mode: Literal["exact", "calibrated"] | None = None
    cursor: str | None = Field(default=None, min_length=1, max_length=512)
    model_pass: bool = False


class PolicyPropose(Body):
    request_id: UUID
    body: dict[str, JsonValue]
    effective_at: datetime | None = None


class DigestDecision(Body):
    """Terminal-only activation of the exact displayed digest at an expected revision."""

    request_id: UUID
    digest: str = Field(pattern=_DIGEST)
    expected_revision: int = Field(ge=1)


class PolicyActivate(DigestDecision):
    pass


class ExceptionPropose(Body):
    request_id: UUID
    finding: UUID
    reason: str = Field(min_length=1, max_length=400)
    expires_at: datetime


class ExceptionActivate(DigestDecision):
    pass


class PublicationPreview(Body):
    """``APPROVE`` is never offered; ``REQUEST_CHANGES`` needs a blocking selected finding."""

    request_id: UUID
    event: Literal["COMMENT", "REQUEST_CHANGES"] | None = None
    findings: list[UUID] | None = Field(default=None, max_length=64)


class PublicationApprove(DigestDecision):
    pass


class PublicationReconcile(Body):
    request_id: UUID
    expected_revision: int = Field(ge=1)
