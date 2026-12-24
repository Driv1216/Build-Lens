"""Compile execution obligations from an approved Plan without accepting model verdicts."""

from buildlens.application.tools import ToolError
from buildlens.domain.build_verification import (
    ChangeRequirement,
    PropertyClass,
    VerificationObligation,
)
from buildlens.domain.planning import Family, Revision
from buildlens.domain.source import digest

_CLASSES: dict[Family, PropertyClass] = {
    "interface": "contract",
    "api": "contract",
    "database": "persistence",
    "architecture": "static",
    "security": "security",
    "other": "behavior",
}


def compile_obligations(revision: Revision, strategy: str) -> tuple[VerificationObligation, ...]:
    if strategy not in {item.id for item in revision.draft.strategies}:
        raise ToolError("BUILD_STRATEGY_INVALID", "invalid")
    requirements = {
        item.id: item for item in (*revision.intent.requirements, *revision.intent.constraints)
    }
    if len(requirements) != len(revision.intent.requirements) + len(revision.intent.constraints):
        raise ToolError("BUILD_REQUIREMENT_ID_CONFLICT", "invalid")
    compiled: dict[str, VerificationObligation] = {}
    for source in revision.obligations:
        if source.strategy not in {None, strategy}:
            continue
        requirement = requirements.get(source.requirement or "")
        mandatory = source.origin == "derived" or bool(requirement and requirement.hard)
        obligation = VerificationObligation(
            id=source.id,
            origin="plan",
            property_class=_CLASSES[source.family],
            property=source.property,
            mandatory=mandatory,
            critical=source.critical or bool(requirement and requirement.hard),
            target=source.target,
            setup=source.setup,
            expected=source.assertion,
            source_requirement=source.requirement,
        )
        if source.id in compiled:
            raise ToolError("BUILD_OBLIGATION_ID_CONFLICT", "invalid")
        compiled[source.id] = obligation
    # Keep an explicit hard requirement even when a synthesized Plan fails to
    # associate it with a native property obligation.
    represented = {item.source_requirement for item in compiled.values() if item.mandatory}
    for requirement in requirements.values():
        if not requirement.hard or requirement.id in represented:
            continue
        key = "requirement-" + digest([strategy, requirement.id])[:24]
        if key in compiled:
            raise ToolError("BUILD_OBLIGATION_ID_CONFLICT", "invalid")
        compiled[key] = VerificationObligation(
            id=key,
            origin="owner_requirement" if requirement.origin == "developer_explicit" else "plan",
            property_class=_CLASSES[requirement.family],
            property=requirement.text,
            expected=requirement.text,
            mandatory=True,
            critical=True,
            source_requirement=requirement.id,
        )
    if not compiled:
        compiled["approved-objective"] = VerificationObligation(
            id="approved-objective",
            origin="owner_requirement",
            property_class="behavior",
            property=revision.intent.objective,
            expected=revision.intent.objective,
            mandatory=True,
            critical=True,
        )
    if revision.visual:
        if revision.visual.mode != "edit" or revision.visual.strategy != strategy:
            raise ToolError("VISUAL_STRATEGY_INVALID", "denied")
        for visual in revision.visual.compile():
            if visual.id in compiled:
                raise ToolError("BUILD_OBLIGATION_ID_CONFLICT", "invalid")
            compiled[visual.id] = visual
    return tuple(compiled[key] for key in sorted(compiled))


def change_requirements(
    revision: Revision, obligations: tuple[VerificationObligation, ...]
) -> tuple[ChangeRequirement, ...]:
    """Requirements that ask for new behaviour, which preservation alone cannot show.

    Constraints and derived properties state what must keep holding, so a check that already
    passed on the baseline is the right evidence for them. Static and toolchain classes make
    no behavioural claim. Visual predicates compare against their own approved reference.
    """
    groups = [
        (
            requirement.id,
            tuple(
                item
                for item in obligations
                if item.source_requirement == requirement.id
                and item.property_class not in {"static", "toolchain"}
            ),
        )
        for requirement in revision.intent.requirements
    ]
    groups.append(
        ("approved-objective", tuple(i for i in obligations if i.id == "approved-objective"))
    )
    return tuple(
        ChangeRequirement(requirement=name, obligations=tuple(item.id for item in members))
        for name, members in groups
        if any(item.mandatory for item in members)
    )
