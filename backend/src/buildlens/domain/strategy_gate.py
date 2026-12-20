"""The gate only covers encoded dependencies. An exception never changes a verdict."""

from typing import Any

from pydantic import Field

from buildlens.domain.planning import Revision, Strategy
from buildlens.domain.source import digest
from buildlens.domain.tools import Contract


class Approval(Contract):
    review: str = Field(pattern="^[a-f0-9]{64}$")
    exceptions: dict[str, str] = Field(default_factory=dict, max_length=64)


def gate(
    revision: Revision, strategy: Strategy, resolved: dict[str, dict[str, Any]] | None = None
) -> dict[str, Any]:
    blockers: dict[str, Any] = {}
    warnings: list[Any] = [*revision.gaps, *revision.draft.assumptions]
    invalid = []
    claims = {c.id: c for c in revision.draft.claims}
    if len(claims) != len(revision.draft.claims):
        invalid.append("DUPLICATE_CLAIM_ID")
    relied = set()
    for p in strategy.premises:
        claim = claims.get(p.claim)
        if not claim:
            invalid.append("MISSING_PREMISE_CLAIM:" + p.claim)
            continue
        relied.add(p.claim)
        item = {
            **p.model_dump(),
            "text": claim.text,
            "status": "unresolved",
            "citations": claim.evidence,
        }
        if resolved and p.claim in resolved:
            item.update(resolved[p.claim])
            if item["status"] == "established":
                continue
        blockers[digest(item)] = item
    warnings.extend(c.text for c in claims.values() if c.id not in relied)
    for check in revision.checks:
        if check.strategy not in (None, strategy.id) or check.status == "supported_satisfaction":
            continue
        if check.code in {
            "MISSING_STATE_PREREQUISITE",
            "CONFLICTING_PRECEDING_EFFECTS",
            "UNORDERED_CONFLICTING_WRITE",
            "CONTRADICTORY_BASELINE",
            "CONTRADICTORY_PRECONDITIONS",
        }:
            blockers[digest(check.model_dump())] = check.model_dump()
        elif check.code == "INVALID_CITATION" and relied.intersection(check.subjects):
            invalid.append("INVALID_CITATION")
        else:
            warnings.append(check.model_dump())
    return dict(
        version="strategy.v1",
        assessments=resolved or {},
        strategy=strategy.id,
        blockers=blockers,
        warnings=warnings,
        invalid=invalid,
        coverage="encoded prerequisites and declared factual dependencies",
    )
