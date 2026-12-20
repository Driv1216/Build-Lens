"""Trusted invocation policy and disclosure algebra; repository/model text grants nothing."""

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from pydantic import Field

from buildlens.domain.source import digest
from buildlens.domain.tools import Contract, Json

POLICY_VERSION = "native-policy.v1"


class Disclosure(Contract):
    version: Literal[1] = 1
    classification: Literal["approval_required", "local_only", "unknown"] = "unknown"
    dependencies: list[str] = Field(default_factory=list)
    content_digest: str

    def external(self) -> bool:
        return self.classification == "approval_required" and bool(self.dependencies)


def combine(items: list[Disclosure], content: object) -> Disclosure:
    classes = {item.classification for item in items}
    classification: Literal["approval_required", "local_only", "unknown"] = "approval_required"
    if not items or "unknown" in classes:
        classification = "unknown"
    if "local_only" in classes:
        classification = "local_only"
    return Disclosure(
        classification=classification,
        dependencies=sorted({key for item in items for key in item.dependencies}),
        content_digest=digest(content),
    )


@dataclass(frozen=True)
class Decision:
    project: UUID
    snapshot: UUID
    caller: str
    purpose: str
    capability: str
    request_digest: str
    authority_digest: str
    allowed: bool
    reason: str
    attempt: UUID
    policy: str = POLICY_VERSION
    run: UUID | None = None
    fence: int | None = None
    checkpoint: int | None = None
    reservation_digest: str | None = None

    def payload(self) -> Json:
        return {
            "run": str(self.run) if self.run else None,
            "fence": self.fence,
            "checkpoint": self.checkpoint,
            "reservation_digest": self.reservation_digest,
            "snapshot": str(self.snapshot),
            "caller": self.caller,
            "purpose": self.purpose,
            "capability": self.capability,
            "request_digest": self.request_digest,
            "authority_digest": self.authority_digest,
            "allowed": self.allowed,
            "reason": self.reason,
            "policy": self.policy,
            "attempt": str(self.attempt),
        }
