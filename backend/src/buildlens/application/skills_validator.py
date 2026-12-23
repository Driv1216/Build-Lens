"""Stage 36 procedure validation, expansion, obligation compilation and version diffs.

Handwritten, generated and built-in procedures pass through the same validator. A manifest can
only select registered operations within its declared capabilities; it cannot bind arguments
BuildLens fixes itself (that is an attempt to override policy). Dependencies are pinned by
exact content digest and expanded into one bounded acyclic graph: depth three, 32 steps. Typed
branches are allowed on native outcomes; there are no loops, expressions or parallel agents.

Obligations are additive. :func:`compile_additive` keeps every Plan obligation compiled by
``application/build_obligations.py`` unchanged and refuses any skill obligation that would
replace one.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from buildlens.domain.build_verification import VerificationObligation
from buildlens.domain.external import Json
from buildlens.domain.skills import (
    MAX_DEPTH,
    MAX_STEPS,
    SNAPSHOT_ARGUMENT,
    Binding,
    ExpandedStep,
    InputBinding,
    InputSpec,
    NativeOutcome,
    ResolvedBinding,
    RunBudget,
    SkillManifest,
    SkillVersion,
    StepBinding,
    StepSpec,
    StopCondition,
    ValueBinding,
    operation,
    skill_error,
)

VersionResolver = Callable[[SkillVersion, str], SkillVersion]
"""Resolves a dependency alias of ``version``'s manifest to its pinned, trusted version."""


def _topological(steps: tuple[StepSpec, ...]) -> list[StepSpec]:
    by_name = {step.name: step for step in steps}
    for step in steps:
        for need in step.needs:
            if need not in by_name:
                raise skill_error("invalid", "SKILL_STEP_REFERENCE_UNRESOLVED")
    order: list[StepSpec] = []
    state: dict[str, int] = {}

    def visit(step: StepSpec) -> None:
        mark = state.get(step.name, 0)
        if mark == 1:
            raise skill_error("invalid", "SKILL_STEP_CYCLE")
        if mark == 2:
            return
        state[step.name] = 1
        for need in step.needs:
            visit(by_name[need])
        state[step.name] = 2
        order.append(step)

    for step in steps:
        visit(step)
    return order


def _ancestors(steps: tuple[StepSpec, ...]) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for step in _topological(steps):
        found: set[str] = set()
        for need in step.needs:
            found.add(need)
            found |= result[need]
        result[step.name] = found
    return result


def validate_manifest(manifest: SkillManifest) -> tuple[str, ...]:
    """Semantic validation beyond the strict contract. Returns requested operation IDs."""
    steps = manifest.steps
    names = {step.name: step for step in steps}
    inputs = {item.name for item in manifest.inputs}
    aliases = {item.alias for item in manifest.dependencies}
    ancestors = _ancestors(steps)
    capabilities = set(manifest.limits.capabilities)
    requested: list[str] = []
    for step in steps:
        definition = operation(step.operation)
        requested.append(definition.id)
        if definition.capability not in capabilities:
            raise skill_error("denial", "SKILL_CAPABILITY_NOT_DECLARED")
        for argument, binding in step.arguments.items():
            if definition.kind == "include":
                # Bound to the dependency's declared inputs; checked against its pinned
                # manifest by :func:`check_include_inputs` and again at expansion.
                if isinstance(binding, StepBinding):
                    target = names.get(binding.step)
                    if target is None or binding.step not in ancestors[step.name]:
                        raise skill_error("invalid", "SKILL_STEP_BINDING_NOT_UPSTREAM")
                elif isinstance(binding, InputBinding) and binding.input not in inputs:
                    raise skill_error("invalid", "SKILL_INPUT_UNRESOLVED")
                continue
            if argument in definition.fixed:
                raise skill_error("denial", "SKILL_POLICY_OVERRIDE")
            if argument not in definition.arguments and not (
                argument == SNAPSHOT_ARGUMENT and definition.kind == "native_tool"
            ):
                raise skill_error("invalid", "SKILL_ARGUMENT_UNKNOWN")
            if isinstance(binding, InputBinding) and binding.input not in inputs:
                raise skill_error("invalid", "SKILL_INPUT_UNRESOLVED")
            if isinstance(binding, StepBinding):
                target = names.get(binding.step)
                if target is None or binding.step not in ancestors[step.name]:
                    raise skill_error("invalid", "SKILL_STEP_BINDING_NOT_UPSTREAM")
                if target.operation == "skill.include":
                    raise skill_error("invalid", "SKILL_STEP_BINDING_INCLUDE")
        if definition.kind == "include":
            if step.include not in aliases:
                raise skill_error("invalid", "SKILL_DEPENDENCY_UNRESOLVED")
            if step.expected_outputs:
                raise skill_error("invalid", "SKILL_INCLUDE_OUTPUTS")
        if definition.kind == "reference":
            path = step.arguments.get("path")
            if not isinstance(path, ValueBinding) or path.value not in manifest.references:
                raise skill_error("invalid", "SKILL_REFERENCE_NOT_DECLARED")
        if definition.kind in {"link", "confirm"} and step.arguments:
            raise skill_error("invalid", "SKILL_LINK_ARGUMENTS")
        if step.when is not None and names[step.when.step].operation == "skill.include":
            raise skill_error("invalid", "SKILL_BRANCH_ON_INCLUDE")
    for obligation in manifest.obligations:
        for evidence in obligation.evidence_steps:
            target = names.get(evidence)
            if target is None:
                raise skill_error("invalid", "SKILL_OBLIGATION_EVIDENCE_UNRESOLVED")
            if target.operation != "verification.link":
                # A skill cannot declare its own checks passed: only a linked native
                # verification report can decide an obligation.
                raise skill_error("denial", "SKILL_OBLIGATION_SELF_VERIFICATION")
    for finding in manifest.result.finding_steps:
        target = names.get(finding)
        if target is None or target.operation == "skill.include":
            raise skill_error("invalid", "SKILL_RESULT_STEP_UNRESOLVED")
    used = {step.include for step in steps if step.include}
    if used != aliases:
        raise skill_error("invalid", "SKILL_DEPENDENCY_UNUSED")
    return tuple(sorted(set(requested)))


def check_include_inputs(step: StepSpec, dependency: SkillManifest) -> None:
    """An include binds only inputs its pinned dependency declares, and every required
    dependency input without a default."""
    declared = {item.name: item for item in dependency.inputs}
    if set(step.arguments) - set(declared):
        raise skill_error("invalid", "SKILL_DEPENDENCY_INPUT_UNKNOWN")
    for name, spec in declared.items():
        if spec.required and spec.default is None and name not in step.arguments:
            raise skill_error("invalid", "SKILL_DEPENDENCY_INPUT_UNBOUND")


def script_gaps(requirements: tuple[str, ...]) -> tuple[str, ...]:
    """Mandatory scripts can never run in BuildLens; they are reported, never skipped."""
    return tuple(f"script:{path}" for path in requirements)


# ------------------------------------------------------------------ expansion


@dataclass(frozen=True, slots=True)
class Expansion:
    steps: tuple[ExpandedStep, ...]
    budget: RunBudget
    versions: tuple[SkillVersion, ...]
    obligation_steps: dict[str, tuple[int, ...]]
    obligation_specs: tuple[tuple[str, str, VerificationObligation], ...]
    finding_steps: tuple[int, ...]
    stop_conditions: tuple[StopCondition, ...]
    next_action: str


def effective_budget(manifests: list[SkillManifest]) -> RunBudget:
    """The smallest applicable allowance across the root procedure and its closure."""
    return RunBudget(
        max_steps=min([MAX_STEPS, *(item.limits.max_steps for item in manifests)]),
        max_loaded_text_bytes=min(item.limits.max_loaded_text_bytes for item in manifests),
        max_seconds=min(item.limits.max_seconds for item in manifests),
        max_evidence_bytes=min(item.limits.max_evidence_bytes for item in manifests),
        max_provider_calls=min(item.limits.max_provider_calls for item in manifests),
    )


def _resolve(
    binding: Binding,
    inputs: Mapping[str, ResolvedBinding] | None,
    specs: Mapping[str, InputSpec],
    scope: Mapping[str, int],
) -> ResolvedBinding | None:
    """Translate a manifest binding into the root namespace. ``None`` omits an optional
    argument whose dependency input was left unbound."""
    if isinstance(binding, ValueBinding):
        return ResolvedBinding(kind="value", value=binding.value)
    if isinstance(binding, StepBinding):
        return ResolvedBinding(kind="step", ordinal=scope[binding.step], field=binding.field)
    if inputs is None:
        return ResolvedBinding(kind="input", input=binding.input)
    bound = inputs.get(binding.input)
    if bound is not None:
        return bound
    spec = specs[binding.input]
    if spec.default is not None:
        return ResolvedBinding(kind="value", value=spec.default)
    if spec.required:
        raise skill_error("invalid", "SKILL_DEPENDENCY_INPUT_UNBOUND")
    return None


def expand(root: SkillVersion, resolver: VersionResolver) -> Expansion:
    """Expand ``root`` and its pinned dependencies into ordered steps (needs always point at
    lower ordinals). Rejects cycles, excess depth and the expanded step cap."""
    if root.manifest is None:
        raise skill_error("unsupported_contract", "SKILL_GUIDANCE_ONLY")
    collected: list[SkillVersion] = []
    steps: list[ExpandedStep] = []
    obligation_steps: dict[str, tuple[int, ...]] = {}
    obligation_specs: list[tuple[str, str, VerificationObligation]] = []
    findings: list[int] = []
    stops: list[StopCondition] = []
    manifests: list[SkillManifest] = []
    seen: set[str] = set()

    def walk(
        version: SkillVersion,
        depth: int,
        prefix: str,
        bound: Mapping[str, ResolvedBinding] | None,
        entry_needs: tuple[int, ...],
        entry_when: tuple[int, tuple[NativeOutcome, ...]] | None,
        mandatory: bool,
        chain: tuple[str, ...],
    ) -> tuple[int, ...]:
        manifest = version.manifest
        if manifest is None:
            raise skill_error("unsupported_contract", "SKILL_DEPENDENCY_GUIDANCE_ONLY")
        allowed = min(item.limits.max_depth for item in (*manifests, manifest))
        if depth > MAX_DEPTH or depth > allowed:
            raise skill_error("exhausted_budget", "SKILL_DEPTH_EXCEEDED")
        if version.content_digest in chain:
            raise skill_error("invalid", "SKILL_DEPENDENCY_CYCLE")
        manifests.append(manifest)
        if version.id not in {item.id for item in collected}:
            collected.append(version)
        validate_manifest(manifest)
        specs = {item.name: item for item in manifest.inputs}
        origin = f"{version.namespace}/{version.name}@{version.version}"
        scope: dict[str, int] = {}
        include_terminal: dict[str, tuple[int, ...]] = {}
        produced: list[int] = []
        for step in _topological(manifest.steps):
            needs: list[int] = []
            for need in step.needs:
                if need in include_terminal:
                    needs.extend(include_terminal[need])
                else:
                    needs.append(scope[need])
            when = (scope[step.when.step], step.when.outcome) if step.when is not None else None
            if not step.needs:
                needs.extend(entry_needs)
                when = entry_when
            arguments: dict[str, ResolvedBinding] = {}
            for key, value in step.arguments.items():
                resolved = _resolve(value, bound, specs, scope)
                if resolved is not None:
                    arguments[key] = resolved
            definition = operation(step.operation)
            if definition.kind == "include":
                assert step.include is not None
                child = resolver(version, step.include)
                if child.manifest is None:
                    raise skill_error("unsupported_contract", "SKILL_DEPENDENCY_GUIDANCE_ONLY")
                check_include_inputs(step, child.manifest)
                include_terminal[step.name] = walk(
                    child,
                    depth + 1,
                    f"{prefix}{step.include}.",
                    arguments,
                    tuple(sorted(set(needs))),
                    when,
                    mandatory and step.mandatory,
                    (*chain, version.content_digest),
                )
                produced.extend(include_terminal[step.name])
                continue
            ordinal = len(steps)
            if ordinal >= MAX_STEPS:
                raise skill_error("exhausted_budget", "SKILL_STEP_CAP_EXCEEDED")
            qualified = prefix + step.name
            if qualified in seen:
                raise skill_error("invalid", "SKILL_STEP_NAME_COLLISION")
            seen.add(qualified)
            steps.append(
                ExpandedStep(
                    ordinal=ordinal,
                    name=qualified,
                    origin=origin,
                    depth=depth,
                    operation=definition.id,
                    capability=definition.capability,
                    mandatory=mandatory and step.mandatory,
                    needs=tuple(sorted(set(needs))),
                    when=when,
                    arguments=arguments,
                    expected_outputs=step.expected_outputs,
                )
            )
            scope[step.name] = ordinal
            produced.append(ordinal)
        for obligation in manifest.obligations:
            key = f"skill-{prefix}{obligation.id}".replace(".", "-")[:160]
            obligation_steps[key] = tuple(scope[name] for name in obligation.evidence_steps)
            obligation_specs.append(
                (
                    key,
                    origin,
                    VerificationObligation(
                        id=key,
                        origin="repository_policy",
                        property_class=obligation.property_class,
                        property=obligation.property,
                        mandatory=obligation.mandatory and mandatory,
                        critical=obligation.critical,
                        target=obligation.target,
                        setup=obligation.setup,
                        expected=obligation.expected,
                    ),
                )
            )
        findings.extend(scope[name] for name in manifest.result.finding_steps)
        stops.extend(manifest.result.stop_conditions)
        return tuple(produced)

    walk(root, 1, "", None, (), None, True, ())
    budget = effective_budget(manifests)
    if len(steps) > budget.max_steps:
        raise skill_error("exhausted_budget", "SKILL_STEP_CAP_EXCEEDED")
    unique_stops: dict[str, StopCondition] = {}
    for item in stops:
        unique_stops.setdefault(item.code, item)
    return Expansion(
        steps=tuple(steps),
        budget=budget,
        versions=tuple(collected),
        obligation_steps=obligation_steps,
        obligation_specs=tuple(obligation_specs),
        finding_steps=tuple(sorted(set(findings))),
        stop_conditions=tuple(unique_stops.values()),
        next_action=root.manifest.result.next_action,
    )


def compile_additive(
    base: tuple[VerificationObligation, ...],
    additions: tuple[VerificationObligation, ...],
) -> tuple[VerificationObligation, ...]:
    """Union of Plan (or owner) obligations and skill obligations. Base obligations are kept
    exactly; a skill obligation can never share an identifier with one (that would weaken or
    replace it)."""
    compiled = {item.id: item for item in base}
    if len(compiled) != len(base):
        raise skill_error("invalid", "SKILL_BASE_OBLIGATION_CONFLICT")
    for item in additions:
        if item.id in compiled:
            raise skill_error("denial", "SKILL_OBLIGATION_OVERRIDE")
        compiled[item.id] = item
    result = tuple(compiled[key] for key in sorted(compiled))
    for original in base:
        if compiled[original.id] != original:
            raise skill_error("denial", "SKILL_OBLIGATION_OVERRIDE")
    return result


# ------------------------------------------------------------------ diff


def _files(version: SkillVersion | None) -> dict[str, tuple[str, str, bool]]:
    if version is None:
        return {}
    return {item.path: (item.digest, item.role, item.executable) for item in version.files}


def _capabilities(version: SkillVersion | None) -> set[str]:
    if version is None or version.manifest is None:
        return set()
    return set(version.manifest.limits.capabilities)


def diff_versions(old: SkillVersion | None, new: SkillVersion) -> Json:
    """What changed since the prior version. Privilege or provenance changes require a new
    terminal approval (every upgrade is quarantined regardless)."""
    before, after = _files(old), _files(new)
    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    changed = sorted(path for path in set(after) & set(before) if after[path] != before[path])
    permissions = sorted(
        path for path in set(after) & set(before) if after[path][2] != before[path][2]
    )
    old_ops = set(old.requested_operations) if old else set()
    new_ops = set(new.requested_operations)
    old_caps, new_caps = _capabilities(old), _capabilities(new)
    old_pins = {pin.alias: pin.content_digest for pin in old.dependencies} if old else {}
    new_pins = {pin.alias: pin.content_digest for pin in new.dependencies}
    old_steps = (
        {step.name: step.model_dump(mode="json") for step in old.manifest.steps}
        if old and old.manifest
        else {}
    )
    new_steps = (
        {step.name: step.model_dump(mode="json") for step in new.manifest.steps}
        if new.manifest
        else {}
    )
    reasons: list[str] = []
    if new_ops - old_ops or new_caps - old_caps:
        reasons.append("PRIVILEGES_EXPANDED")
    if old is not None and old.provenance.model_dump() != new.provenance.model_dump():
        reasons.append("PROVENANCE_CHANGED")
    if permissions or set(new.scripts) != set(old.scripts if old else ()):
        reasons.append("SCRIPTS_OR_PERMISSIONS_CHANGED")
    if old_pins != new_pins:
        reasons.append("DEPENDENCIES_CHANGED")
    if old is not None and old.license != new.license:
        reasons.append("LICENSE_CHANGED")
    return {
        "from": str(old.id) if old else None,
        "to": str(new.id),
        "from_digest": old.closure_digest if old else None,
        "to_digest": new.closure_digest,
        "files": {"added": added, "removed": removed, "changed": changed},
        "permission_changes": permissions,
        "scripts": {
            "added": sorted(set(new.scripts) - set(old.scripts if old else ())),
            "removed": sorted(set(old.scripts if old else ()) - set(new.scripts)),
        },
        "operations": {"added": sorted(new_ops - old_ops), "removed": sorted(old_ops - new_ops)},
        "capabilities": {
            "added": sorted(new_caps - old_caps),
            "removed": sorted(old_caps - new_caps),
        },
        "dependencies": {
            "added": sorted(set(new_pins) - set(old_pins)),
            "removed": sorted(set(old_pins) - set(new_pins)),
            "changed": sorted(
                alias
                for alias in set(new_pins) & set(old_pins)
                if new_pins[alias] != old_pins[alias]
            ),
        },
        "steps": {
            "added": sorted(set(new_steps) - set(old_steps)),
            "removed": sorted(set(old_steps) - set(new_steps)),
            "changed": sorted(
                name
                for name in set(new_steps) & set(old_steps)
                if new_steps[name] != old_steps[name]
            ),
        },
        "guidance_only": {"from": old.guidance_only if old else None, "to": new.guidance_only},
        "reapproval_reasons": reasons,
        "requires_terminal_approval": True,
    }
