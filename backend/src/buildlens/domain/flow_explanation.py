"""Trace-grounded explanations of a pinned ``FlowTrace`` (D3, INV-8).

An explanation is bound to one pinned trace (its ``trace_digest``), one ``FlowPackage`` (its
``package_digest``) and one confirmed plan (its ``plan_digest``). It never writes flow nodes or
edges and is never Ask evidence. A model only selects facts by id; ``flow-validator.v2`` checks
each against the package and BuildLens writes its sentence. Rejected claims are dropped and only
their reason codes are kept. A kept claim restates the trace: it is not a claim of runtime truth.

Runs made under ``flow-validator.v1`` hold sentences a model wrote. That validator could accept
false ones, so those runs stay readable under their own label and have no ``structure``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from buildlens.domain.flow import FAMILIES
from buildlens.domain.routing import RouteBinding
from buildlens.domain.source import digest

FLOW_OUTBOUND_VERSION = "buildlens.flow.outbound.v2"
FLOW_PACKAGE_VERSION = "flow-package.v2"
FLOW_VALIDATOR_VERSION = "flow-validator.v2"
FLOW_EXPLANATION_SCHEMA = "buildlens_flow_explanation"

# Placeholder bounds (D7).
PACKAGE_STEPS = 160
MAX_CLAIMS = 12
MAX_UNKNOWNS = 6
CLAIM_STEPS = 8
PLAN_TTL_SECONDS = 1_800

PlanState = Literal["planned", "used"]
RunState = Literal["running", "complete", "failed", "abandoned"]
OutcomeKind = Literal[
    "accepted",
    "accepted_with_rejections",
    "rejected",
    "insufficient_evidence",
    "provider_error",
    "incomplete",
    "refused",
]
# A claim is one relation of the flow model, a chain of steps, or one database effect.
CHAIN_PREDICATE = "reaches"
EFFECT_PREDICATE = "database_effect"
PREDICATES: tuple[str, ...] = (CHAIN_PREDICATE, EFFECT_PREDICATE, *FAMILIES)


def explanation_contract() -> dict[str, Any]:
    return {
        "outbound": FLOW_OUTBOUND_VERSION,
        "package": FLOW_PACKAGE_VERSION,
        "validator": FLOW_VALIDATOR_VERSION,
        "schema": FLOW_EXPLANATION_SCHEMA,
        "predicates": list(PREDICATES),
        "bounds": {
            "package_steps": PACKAGE_STEPS,
            "claims": MAX_CLAIMS,
            "unknowns": MAX_UNKNOWNS,
            "claim_steps": CLAIM_STEPS,
            "plan_ttl_seconds": PLAN_TTL_SECONDS,
        },
        "evaluation": "real-model quality evaluation pre-registered and not run",
    }


def explanation_plan_digest(
    trace_digest: str,
    package_digest: str,
    request_digest: str,
    config_digest: str,
    expires_at: datetime,
    contract: dict[str, Any],
) -> str:
    return str(
        digest(
            {
                "trace_digest": trace_digest,
                "package_digest": package_digest,
                "request_digest": request_digest,
                "config_digest": config_digest,
                "expires_at": expires_at.astimezone(UTC).isoformat(),
                "contract": contract,
            }
        )
    )


@dataclass(frozen=True, slots=True)
class ExplanationPlan:
    id: UUID
    project_id: UUID
    project_version_id: UUID
    flow_run_id: UUID
    trace_digest: str
    package_digest: str
    request_digest: str
    request_bytes: int
    config_digest: str
    provider: str
    model: str
    retention_note: str
    plan_digest: str
    created_at: datetime
    expires_at: datetime
    state: PlanState
    route: RouteBinding | None = None


@dataclass(frozen=True, slots=True)
class ExplanationClaim:
    ordinal: int
    level: str
    text: str
    steps: tuple[str, ...]
    citations: tuple[dict[str, Any], ...]
    claim_digest: str
    # The predicate, subject, object and steps the model selected; ``None`` under v1.
    structure: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class ExplanationRun:
    id: UUID
    plan_id: UUID
    project_version_id: UUID
    trace_digest: str
    package_digest: str
    state: RunState
    started_at: datetime
    completed_at: datetime | None
    outcome: str | None = None
    returned_model: str | None = None
    rejection_codes: tuple[str, ...] = ()
    unknowns: tuple[str, ...] = ()
    claims: tuple[ExplanationClaim, ...] = field(default_factory=tuple)
    requests_sent: int = 0
    validator: str | None = None
