"""Owner-declared repository checks. A policy cannot name a host command.

Each item is one registered guest recipe judged by its exit status. The guest image has no
package manager or test framework, so a project whose tests need one must provide a runnable
entry point, or accept a report that says its regression checks were not executed.
"""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from buildlens.domain.build_execution import GuestJob
from buildlens.domain.build_verification import EvidenceTier, PolicyKind, VerificationObligation
from buildlens.domain.source import digest


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PolicyCheck(Contract):
    kind: PolicyKind
    recipe: GuestJob
    mandatory: bool = True

    @model_validator(mode="after")
    def exit_status_only(self) -> "PolicyCheck":
        if self.recipe.probes:
            raise ValueError("A repository policy check is judged by its exit status")
        return self


class RepositoryPolicy(Contract):
    checks: Annotated[tuple[PolicyCheck, ...], Field(min_length=1, max_length=16)]

    @property
    def fingerprint(self) -> str:
        return digest({"contract": "repository-policy.v1", **self.model_dump(mode="json")})

    def obligations(self) -> tuple[VerificationObligation, ...]:
        return tuple(
            VerificationObligation(
                id=f"policy-{index:02d}-{item.kind}",
                origin="repository_policy",
                property_class="toolchain",
                property=f"Repository {item.kind} check exits successfully",
                mandatory=item.mandatory,
                minimum_tier=EvidenceTier.EXECUTION,
                target=item.recipe.target[:300],
                expected="exit status 0",
            )
            for index, item in enumerate(self.checks, 1)
        )
