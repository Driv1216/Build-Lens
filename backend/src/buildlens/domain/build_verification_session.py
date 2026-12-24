"""Verification has its own approval and execution state, independent of implementation."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from buildlens.domain.build_verification import (
    CheckSpec,
    ExecutionReceipt,
    VerificationObligation,
    VerificationReport,
    VerificationScope,
    VerificationTerms,
)
from buildlens.domain.repository_policy import RepositoryPolicy
from buildlens.domain.source import digest

Fingerprint = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class Contract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class BatchShard(Contract):
    """One check with the execution id it must use. Seconds are its declared upper bound."""

    check: Fingerprint
    execution: UUID
    seconds: int = Field(gt=0)


class BatchReservation(Contract):
    """The summed charge taken once, when the batch began."""

    active_seconds: int = Field(gt=0)
    jobs: int = Field(gt=0)
    output_bytes: int = Field(ge=0)


class PendingBatch(Contract):
    id: UUID
    shards: tuple[BatchShard, ...] = Field(min_length=1, max_length=128)
    reservation: BatchReservation

    @model_validator(mode="after")
    def distinct(self) -> "PendingBatch":
        if len({item.check for item in self.shards}) != len(self.shards) or len(
            {item.execution for item in self.shards}
        ) != len(self.shards):
            raise ValueError("Batch shards must be distinct")
        return self


class VerificationSession(Contract):
    id: UUID
    project: UUID
    run: UUID
    build_generation: int = Field(ge=0)
    generation: int = Field(default=0, ge=0)
    scope: VerificationScope
    obligations: tuple[VerificationObligation, ...] = Field(max_length=256)
    checks: tuple[CheckSpec, ...] = Field(max_length=128)
    terms: VerificationTerms | None = Field(default=None, exclude_if=lambda v: v is None)
    policy: RepositoryPolicy | None = Field(default=None, exclude_if=lambda v: v is None)
    status: Literal["approval_required", "approved", "running", "complete", "cancelled"] = (
        "approval_required"
    )
    pending_check: Fingerprint | None = None
    pending_execution: UUID | None = None
    pending_batch: PendingBatch | None = Field(default=None, exclude_if=lambda v: v is None)
    receipts: tuple[ExecutionReceipt, ...] = Field(default=(), max_length=256)
    report: VerificationReport | None = None

    @property
    def approval_digest(self) -> str:
        payload: dict[str, object] = {
            "contract": "build-verification-approval.v1",
            "id": str(self.id),
            "project": str(self.project),
            "run": str(self.run),
            "scope": self.scope.model_dump(mode="json"),
            "obligations": [item.model_dump(mode="json") for item in self.obligations],
            "checks": [item.model_dump(mode="json") for item in self.checks],
        }
        if self.terms is not None:
            payload |= {
                "contract": "build-verification-approval.v2",
                "terms": self.terms.model_dump(mode="json"),
                "policy": self.policy.model_dump(mode="json") if self.policy else None,
            }
        return digest(payload)

    @property
    def scope_digest(self) -> str:
        return digest(self.scope.model_dump(mode="json"))

    @property
    def fingerprint(self) -> str:
        return digest(self.model_dump(mode="json"))

    def changed(self, **updates: object) -> "VerificationSession":
        payload = self.model_dump(mode="python")
        payload.update(updates)
        payload["generation"] = self.generation + 1
        result: VerificationSession = VerificationSession.model_validate(payload)
        return result
