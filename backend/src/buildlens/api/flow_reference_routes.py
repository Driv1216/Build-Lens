"""Who uses a symbol, and what it uses: one page of the flow run's reference index."""

from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from buildlens.api.dependencies import get_flow_reference_service
from buildlens.application.flow_references import MAX_REFERENCES, FlowReferenceService

router = APIRouter(
    prefix="/api/v1/projects/{project_id}/snapshots/{snapshot_id}/references",
    tags=["flow"],
)

Kind = Literal[
    "calls", "may_call", "registers", "injects", "routes", "constructs", "renders", "reads",
    "value", "type", "decorator", "base",
]  # fmt: skip


class DeclarationResponse(BaseModel):
    key: str
    label: str | None = None
    locator: str | None = None
    identity: str | None = None
    language: str | None = None
    declaration: str | None = None


class ReferenceResponse(DeclarationResponse):
    kind: str
    tier: str
    conditions: list[str]
    sites: int
    lines: list[int]
    edges: list[str]
    edge_count: int
    itself: bool


class CompletenessResponse(BaseModel):
    verdict: Literal["complete_in_model", "incomplete"]
    reasons: list[str]
    possible_unresolved_uses: int


class ReferencesResponse(BaseModel):
    contract: str
    run_id: UUID
    graph_digest: str
    freshness_reasons: list[str]
    direction: Literal["in", "out"]
    symbol: DeclarationResponse | None
    candidates: list[DeclarationResponse]
    items: list[ReferenceResponse]
    counts: dict[str, dict[str, int]]
    next: int | None
    completeness: CompletenessResponse
    note: str


@router.get("", response_model=ReferencesResponse)
def references(
    project_id: UUID,
    snapshot_id: UUID,
    symbol: str = Query(min_length=1, max_length=1024),
    direction: Literal["in", "out"] = "in",
    kind: list[Kind] = Query(default=[]),
    tier: Literal["observed", "derived", "inferred", "unknown"] | None = Query(
        default=None, description="The weakest confidence tier to include."
    ),
    run_id: UUID | None = None,
    cursor: int = Query(default=-1, ge=-1),
    limit: int = Query(default=50, ge=1, le=MAX_REFERENCES),
    service: FlowReferenceService = Depends(get_flow_reference_service),
) -> dict[str, Any]:
    return service.find(
        project_id,
        snapshot_id,
        run_id,
        symbol,
        incoming=direction == "in",
        kinds=tuple(kind),
        tier=tier,
        after=cursor,
        limit=limit,
    )
