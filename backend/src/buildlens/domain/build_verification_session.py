"""Verification has its own approval and execution state, independent of implementation."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from buildlens.domain.build_verification import (
    CheckSpec,
    ExecutionReceipt,
    VerificationObligation,
    VerificationReport,
    VerificationScope,
)
from buildlens.domain.source import digest

Fingerprint = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class VerificationSession(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    id: UUID
    project: UUID
    run: UUID
    build_generation: int = Field(ge=0)
    generation: int = Field(default=0, ge=0)
    scope: VerificationScope
    obligations: tuple[VerificationObligation, ...] = Field(max_length=256)
    checks: tuple[CheckSpec, ...] = Field(max_length=128)
    status: Literal["approval_required", "approved", "running", "complete", "cancelled"] = (
        "approval_required"
    )
    pending_check: Fingerprint | None = None
    pending_execution: UUID | None = None
    receipts: tuple[ExecutionReceipt, ...] = Field(default=(), max_length=256)
    report: VerificationReport | None = None

    @property
    def approval_digest(self) -> str:
        return digest(
            {
                "contract": "build-verification-approval.v1",
                "id": str(self.id),
                "project": str(self.project),
                "run": str(self.run),
                "scope": self.scope.model_dump(mode="json"),
                "obligations": [item.model_dump(mode="json") for item in self.obligations],
                "checks": [item.model_dump(mode="json") for item in self.checks],
            }
        )

    @property
    def fingerprint(self) -> str:
        return digest(self.model_dump(mode="json"))

    def changed(self, **updates: object) -> "VerificationSession":
        payload = self.model_dump(mode="python")
        payload.update(updates)
        payload["generation"] = self.generation + 1
        result: VerificationSession = VerificationSession.model_validate(payload)
        return result
