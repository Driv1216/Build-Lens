"""Task budgets are bounded operator grants. Usage survives a grant extension."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from buildlens.domain.source import digest

Positive = Annotated[int, Field(gt=0, strict=True)]
Fingerprint = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class WorkBudget(Contract):
    model_admissions: Positive
    model_tokens: Positive
    edit_batches: Positive
    diagnostic_jobs: Positive
    verification_jobs: Positive
    active_seconds: Positive
    repair_attempts_per_failure: Positive
    source_bytes: Positive
    graph_pages: Positive
    output_bytes: Positive

    def limits(self) -> dict[str, int]:
        return {
            name: value
            for name, value in self.model_dump().items()
            if name != "repair_attempts_per_failure"
        }


class VMBudget(Contract):
    vcpus: Positive
    memory_mib: Positive
    writable_disk_mib: Positive


class BuildBudget(Contract):
    profile: Literal["small", "standard", "extended"]
    work: WorkBudget
    vm: VMBudget

    def fits(self, ceiling: "BuildBudget") -> bool:
        return all(
            value <= getattr(limit, key)
            for current, limit in ((self.work, ceiling.work), (self.vm, ceiling.vm))
            for key, value in current.model_dump().items()
        )


SMALL = BuildBudget(
    profile="small",
    work=WorkBudget(
        model_admissions=6,
        model_tokens=40_000,
        edit_batches=6,
        diagnostic_jobs=5,
        verification_jobs=8,
        active_seconds=1200,
        repair_attempts_per_failure=2,
        source_bytes=16 * 1024**2,
        graph_pages=32,
        output_bytes=1024**2,
    ),
    vm=VMBudget(vcpus=2, memory_mib=2048, writable_disk_mib=8192),
)
STANDARD = BuildBudget(
    profile="standard",
    work=WorkBudget(
        model_admissions=12,
        model_tokens=120_000,
        edit_batches=12,
        diagnostic_jobs=10,
        verification_jobs=16,
        active_seconds=2700,
        repair_attempts_per_failure=3,
        source_bytes=64 * 1024**2,
        graph_pages=128,
        output_bytes=4 * 1024**2,
    ),
    vm=VMBudget(vcpus=2, memory_mib=4096, writable_disk_mib=16384),
)


class BudgetExtension(Contract):
    run: UUID
    previous_grant: Fingerprint
    generation: Annotated[int, Field(ge=1)]
    requested: BuildBudget
    reason: Annotated[str, Field(min_length=1, max_length=1000)]

    @property
    def fingerprint(self) -> str:
        return digest(self.model_dump(mode="json"))


def authorize_extension(
    proposal: BudgetExtension,
    *,
    run: UUID,
    current_grant: str,
    generation: int,
    current_budget: BuildBudget,
    policy_ceiling: BuildBudget,
    approved_digest: str,
) -> BuildBudget:
    """Validate a trusted caller's exact approval before applying it to the existing ledger."""
    if (
        proposal.run != run
        or proposal.previous_grant != current_grant
        or proposal.generation != generation
        or proposal.fingerprint != approved_digest
    ):
        raise ValueError("BUDGET_EXTENSION_AUTHORITY_CHANGED")
    if not current_budget.fits(proposal.requested):
        raise ValueError("BUDGET_EXTENSION_CANNOT_REDUCE_LIMITS")
    if not proposal.requested.fits(policy_ceiling):
        raise ValueError("BUDGET_EXTENSION_EXCEEDS_POLICY")
    return proposal.requested
