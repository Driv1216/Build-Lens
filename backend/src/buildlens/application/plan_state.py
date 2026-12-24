"""Durable checkpoints and planning persistence boundary."""

from collections.abc import Callable
from typing import Literal, Protocol
from uuid import UUID

from pydantic import Field

from buildlens.domain.planning import Draft, Intent, Revision
from buildlens.domain.routing import RouteBinding
from buildlens.domain.tools import Contract, Json


class Pending(Contract):
    nonce: UUID
    digest: str
    configuration_digest: str
    evidence_ids: list[str]
    expires_at: float
    route: RouteBinding | None = Field(default=None, exclude_if=lambda value: value is None)
    """The frozen Stage 34 route. ``digest`` then covers it as well as the request bytes."""


class Candidate(Contract):
    id: UUID
    digest: str
    strategy: str
    change_ids: list[str]
    locator: str
    operations: list[Json]
    baseline: Json
    change_digests: dict[str, str] = Field(default_factory=dict)
    status: Literal["pending", "confirmed", "unresolved"] = "pending"
    result: str | None = None
    reason: str | None = None


class PlanState(Contract):
    id: UUID
    project: UUID
    intent: Intent
    input_digest: str
    generation: UUID
    parent: UUID | None = None
    publication_request: UUID | None = None
    status: Literal[
        "new",
        "prepared",
        "awaiting_outbound",
        "draft",
        "published",
        "cancelled",
        "expired",
        "stale",
    ] = "new"
    active_lease: UUID | None = None
    active_started_at: float = 0
    active_until: float = 0
    expires_at: float
    active_seconds: float = 0
    invocations: int = 0
    source_bytes: int = 0
    projected_bytes: int = 0
    provider_calls: int = 0
    supplemental_done: bool = False
    authority: Json = Field(default_factory=dict)
    import_disclosures: list[Json] = Field(default_factory=list)
    disclosures: dict[str, Json] = Field(default_factory=dict)
    evidence: list[Json] = Field(default_factory=list)
    recipes: list[Json] = Field(default_factory=list)
    analysis: list[Json] = Field(default_factory=list)
    receipts: list[UUID] = Field(default_factory=list)
    receipt_digests: dict[UUID, str] = Field(default_factory=dict)
    draft: Draft = Field(default_factory=Draft)
    candidates: list[Candidate] = Field(default_factory=list)
    provider_activity: list[Json] = Field(default_factory=list)
    pending: Pending | None = None
    gaps: list[str] = Field(default_factory=list)


Change = Callable[[PlanState], PlanState]


class Plans(Protocol):
    def create(self, state: PlanState) -> PlanState: ...
    def get(self, project: UUID, plan: UUID) -> PlanState: ...
    def list_plans(self, project: UUID, limit: int, offset: int) -> list[Json]: ...
    def change(
        self,
        project: UUID,
        plan: UUID,
        change: Change,
        *,
        verify_authority: bool = False,
        revision: Revision | None = None,
    ) -> PlanState: ...
    def revisions(self, project: UUID, plan: UUID, limit: int, offset: int) -> list[Json]: ...
    def revision(self, project: UUID, plan: UUID, revision: UUID) -> tuple[Revision, str, bool]: ...
    def canonical_revision(self, project: UUID, plan: UUID, revision: UUID) -> bytes: ...
    def approve(self, project: UUID, plan: UUID, revision: UUID, digest: str) -> None: ...
