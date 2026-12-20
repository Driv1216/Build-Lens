"""Compile exact coverage before the existing verifier can reserve any physical work."""

from typing import Self
from uuid import UUID

from pydantic import Field, model_validator

from buildlens.application.tools import ToolError
from buildlens.domain.build_verification import CheckSpec, Contract, Digest, EvidenceTier
from buildlens.domain.source import digest
from buildlens.domain.visual import Attachment, VisualPredicate


class Coverage(Contract):
    snapshot: UUID
    strategy: str = Field(min_length=1, max_length=80)
    predicates: tuple[VisualPredicate, ...] = Field(default=(), max_length=16)
    diagnostic_job: Digest | None = None

    @model_validator(mode="after")
    def distinct(self) -> Self:
        keys = [(v.reference, v.scenario, v.property, v.region) for v in self.predicates]
        if bool(self.predicates) == bool(self.diagnostic_job) or len(set(keys)) != len(keys):
            raise ValueError("Choose distinct cases or an exact diagnostic job")
        return self

    def attachment(self) -> Attachment:
        return Attachment(
            strategy=self.strategy,
            mode="diagnostic" if self.diagnostic_job else "edit",
            coverage=digest(self.model_dump(mode="json")),
            references=tuple(dict.fromkeys(v.reference for v in self.predicates)),
            obligations=tuple(v.identity for v in self.predicates),
        )


def enforce(attachment: Attachment | None, checks: tuple[CheckSpec, ...]) -> None:
    visual = [c for c in checks if c.parameters.get("visual") is not None]
    if not attachment:
        if visual:
            raise ToolError("UNAPPROVED_VISUAL_CHECK", "denied")
        return
    error = ToolError("VISUAL_COVERAGE_INCOMPLETE", "denied")
    if attachment.mode != "edit" or not visual:
        raise error
    seen = set()
    semantic_cases: set[str] = set()
    guards = {
        c.fingerprint
        for c in checks
        if c.required
        and c.obligation.mandatory
        and (
            c.obligation.required_tier < EvidenceTier.INDEPENDENT
            or c.evidence_kind == "independent_probe"
        )
        and c.obligation.property_class in {"behavior", "contract", "persistence"}
        and c.parameters.get("kind")
        in {"http", "persistence", "browser", "browser_persistence", "stdout"}
        and c.parameters.get("comparison_order") == "paired.v1"
        and int(str(c.parameters.get("repeats", 0))) >= 2
    }
    for check in visual:
        predicate = VisualPredicate.model_validate(check.parameters["visual"])
        if (
            not check.required
            or check.obligation.id != predicate.identity
            or check.id != predicate.identity
            or predicate.identity in seen
            or not set(predicate.guards) <= guards
        ):
            raise error
        from buildlens.domain.runtime_exploration import ServiceJob

        job = ServiceJob.model_validate(check.parameters["job"])
        if job.scenario.visual != predicate.capture or check.parameters.get("kind") != "visual":
            raise error
        target = next(a for a in job.scenario.actions if a.id == predicate.capture.target)
        binding = digest(
            [
                predicate.reference_digest,
                predicate.property,
                predicate.region,
                predicate.capture.model_dump(mode="json", exclude={"target", "state"}),
                [a.model_dump(mode="json", exclude={"id"}) for a in job.scenario.actions],
                target.model_dump(mode="json", exclude={"id"}),
            ]
        )
        if binding in semantic_cases or predicate.scenario != job.fingerprint:
            raise error
        semantic_cases.add(binding)
        seen.add(predicate.identity)
    if seen != set(attachment.obligations) or len(seen) != len(attachment.obligations):
        raise error
    if any(c.obligation.id in seen and c not in visual for c in checks):
        raise error
