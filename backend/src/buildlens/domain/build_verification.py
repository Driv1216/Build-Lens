"""Milestone B obligation, evidence and verdict rules."""

import builtins
from collections.abc import Callable, Iterable
from enum import IntEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from buildlens.domain.source import digest

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Identifier = Annotated[str, Field(min_length=1, max_length=160)]


class EvidenceTier(IntEnum):
    CLAIM = 0
    EXECUTION = 1
    CONTROLLED = 2
    INDEPENDENT = 3


PropertyClass = Literal["toolchain", "static", "behavior", "security", "persistence", "contract"]
Observation = Literal["satisfied", "violated", "unresolved"]
EvidenceKind = Literal[
    "workload_claim", "supervised_execution", "controlled_check", "independent_probe"
]

_EVIDENCE_TIERS: dict[EvidenceKind, EvidenceTier] = {
    "workload_claim": EvidenceTier.CLAIM,
    "supervised_execution": EvidenceTier.EXECUTION,
    "controlled_check": EvidenceTier.CONTROLLED,
    "independent_probe": EvidenceTier.INDEPENDENT,
}


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class VerificationScope(Contract):
    project: UUID
    run: UUID
    checkpoint: Digest
    input_manifest: Digest
    environment: Digest
    specification: Digest
    material_impact_resolved: bool
    material_impact_review: Digest | None = None


class VerificationObligation(Contract):
    id: Identifier
    origin: Literal["owner_requirement", "plan", "repository_policy", "observed_impact"]
    property_class: PropertyClass
    property: Annotated[str, Field(min_length=1, max_length=2000)]
    mandatory: bool = True
    critical: bool = False
    minimum_tier: EvidenceTier = EvidenceTier.CONTROLLED
    target: Annotated[str, Field(max_length=300)] = ""
    setup: Annotated[str, Field(max_length=4000)] = ""
    expected: Annotated[str, Field(max_length=4000)] = ""
    source_requirement: Annotated[str, Field(max_length=80)] | None = None

    @builtins.property
    def required_tier(self) -> EvidenceTier:
        if self.critical and self.property_class in {
            "behavior",
            "security",
            "persistence",
            "contract",
        }:
            return EvidenceTier.INDEPENDENT
        floor = (
            EvidenceTier.EXECUTION
            if self.property_class == "toolchain"
            else EvidenceTier.CONTROLLED
        )
        return max(self.minimum_tier, floor)


class CheckSpec(Contract):
    id: Identifier
    obligation: VerificationObligation
    recipe: Digest
    oracle: Digest
    selectors: Digest
    assertion: Annotated[str, Field(min_length=1, max_length=2000)]
    evidence_kind: EvidenceKind
    required: bool = True
    parameters: dict[str, JsonValue] = Field(default_factory=dict)

    @property
    def fingerprint(self) -> str:
        payload = self.model_dump(mode="json")
        if not self.parameters:
            payload.pop("parameters")
        result: str = digest(payload)
        return result


class EvidenceBasis(Contract):
    """Authentication establishes the speaker; these fields describe what it observed.

    Host capture of candidate stdout does not turn a candidate assertion into
    a host-owned oracle. Trusted runner admission, rather than model labels,
    supplies these fields after the registered check physically executes.
    """

    observation_source: Literal["host", "guest_supervisor", "workload"] = "workload"
    assertion_source: Literal["host_oracle", "protected_guest_oracle", "candidate"] = "candidate"
    oracle: Digest | None = None
    candidate_controls_oracle: bool = True
    boundary: Literal[
        "none", "stdio", "protocol", "persistence_restart", "containment", "browser"
    ] = "none"


def _admissible_basis(receipt: "ExecutionReceipt", check: CheckSpec) -> bool:
    basis = receipt.basis
    if check.evidence_kind == "workload_claim":
        return False
    if check.evidence_kind == "supervised_execution":
        return basis.observation_source in {"host", "guest_supervisor"}
    if (
        basis.oracle != check.oracle
        or basis.candidate_controls_oracle
        or basis.assertion_source == "candidate"
        or basis.observation_source == "workload"
    ):
        return False
    if check.evidence_kind == "controlled_check":
        return True
    if (
        basis.observation_source != "host"
        or basis.assertion_source != "host_oracle"
        or basis.boundary == "none"
    ):
        return False
    if check.obligation.property_class == "persistence":
        return basis.boundary == "persistence_restart"
    if check.obligation.property_class == "contract":
        return basis.boundary in {"protocol", "persistence_restart"}
    if check.obligation.property_class == "security":
        return basis.boundary in {"protocol", "containment", "persistence_restart"}
    return True


class ExecutionReceipt(Contract):
    version: Literal["build-execution.v1"] = "build-execution.v1"
    id: UUID
    scope: VerificationScope
    check: Digest
    evidence_kind: EvidenceKind
    outcome: Observation
    termination: Literal["completed", "timeout", "cancelled", "resource_limit", "unknown"]
    observations: Digest
    basis: EvidenceBasis = Field(default_factory=EvidenceBasis)
    key_id: Identifier
    signature: Annotated[str, Field(min_length=1, max_length=512)]

    def signing_payload(self) -> bytes:
        payload = self.model_dump(mode="json", exclude={"signature"})
        if payload["scope"].get("material_impact_review") is None:
            payload["scope"].pop("material_impact_review", None)
        identity: str = digest(payload)
        return ("buildlens/execution-receipt/v1:" + identity).encode("ascii")


class ObligationVerdict(Contract):
    obligation: Identifier
    mandatory: bool
    required_tier: EvidenceTier
    outcome: Observation
    receipts: tuple[UUID, ...]
    reason: Literal[
        "supported", "refuted", "conflicting_observations", "missing_admissible_evidence"
    ]


class VerificationReport(Contract):
    version: Literal["build-verification.v1"] = "build-verification.v1"
    scope: VerificationScope
    status: Literal["verified", "failed", "partial", "unverified"]
    obligations: tuple[ObligationVerdict, ...]


def specification_digest(
    obligations: Iterable[VerificationObligation], checks: Iterable[CheckSpec]
) -> str:
    result: str = digest(
        {
            "obligations": [item.model_dump(mode="json") for item in obligations],
            "checks": [item.fingerprint for item in checks],
        }
    )

    return result


def assess(
    scope: VerificationScope,
    obligations: Iterable[VerificationObligation],
    checks: Iterable[CheckSpec],
    receipts: Iterable[ExecutionReceipt],
    authenticate: Callable[[ExecutionReceipt], bool],
) -> VerificationReport:
    """Reduce admitted observations. The caller supplies the trusted host key verifier."""
    required = tuple(obligations)
    indexed = {obligation.id: obligation for obligation in required}
    if len(indexed) != len(required):
        raise ValueError("Duplicate verification obligation")
    by_check: dict[str, CheckSpec] = {}
    spec_checks = tuple(checks)
    if specification_digest(required, spec_checks) != scope.specification:
        raise ValueError("Verification specification digest mismatch")
    check_ids: set[str] = set()
    for check in spec_checks:
        if indexed.get(check.obligation.id) != check.obligation:
            raise ValueError("Check targets a different obligation")
        if check.fingerprint in by_check or check.id in check_ids:
            raise ValueError("Duplicate verification check")
        check_ids.add(check.id)
        by_check[check.fingerprint] = check

    observations: dict[str, list[ExecutionReceipt]] = {key: [] for key in indexed}
    required_checks: dict[str, set[str]] = {key: set() for key in indexed}
    for fingerprint, check in by_check.items():
        if check.required:
            required_checks[check.obligation.id].add(fingerprint)
    seen: dict[UUID, ExecutionReceipt] = {}
    conflicted: set[UUID] = set()
    for receipt in receipts:
        if receipt.scope != scope or not authenticate(receipt):
            continue
        previous = seen.setdefault(receipt.id, receipt)
        if previous != receipt:
            conflicted.add(receipt.id)
    for receipt in seen.values():
        matched_check = by_check.get(receipt.check)
        if (
            matched_check is None
            or receipt.id in conflicted
            or receipt.termination != "completed"
            or receipt.evidence_kind != matched_check.evidence_kind
            or not _admissible_basis(receipt, matched_check)
            or _EVIDENCE_TIERS[receipt.evidence_kind] < matched_check.obligation.required_tier
        ):
            continue
        observations[matched_check.obligation.id].append(receipt)

    verdicts = tuple(
        _verdict(item, observations[item.id], required_checks[item.id]) for item in required
    )
    mandatory = tuple(item for item in verdicts if item.mandatory)
    status: Literal["verified", "failed", "partial", "unverified"]
    if any(item.outcome == "violated" for item in mandatory):
        status = "failed"
    elif (
        mandatory
        and all(item.outcome == "satisfied" for item in mandatory)
        and scope.material_impact_resolved
        and not conflicted
    ):
        status = "verified"
    elif any(item.outcome != "unresolved" for item in verdicts):
        status = "partial"
    else:
        status = "unverified"
    return VerificationReport(scope=scope, status=status, obligations=verdicts)


def _verdict(
    obligation: VerificationObligation,
    observations: list[ExecutionReceipt],
    required_checks: set[str],
) -> ObligationVerdict:
    by_check: dict[str, set[Observation]] = {}
    for receipt in observations:
        by_check.setdefault(receipt.check, set()).add(receipt.outcome)
    outcome: Observation = "unresolved"
    reason: Literal[
        "supported", "refuted", "conflicting_observations", "missing_admissible_evidence"
    ] = "missing_admissible_evidence"
    if any(
        "violated" in observed and "satisfied" not in observed for observed in by_check.values()
    ):
        outcome, reason = "violated", "refuted"
    elif any(len(observed) > 1 for observed in by_check.values()):
        reason = "conflicting_observations"
    elif required_checks and all(by_check.get(key) == {"satisfied"} for key in required_checks):
        outcome, reason = "satisfied", "supported"
    return ObligationVerdict(
        obligation=obligation.id,
        mandatory=obligation.mandatory,
        required_tier=obligation.required_tier,
        outcome=outcome,
        receipts=tuple(sorted(receipt.id for receipt in observations)),
        reason=reason,
    )
