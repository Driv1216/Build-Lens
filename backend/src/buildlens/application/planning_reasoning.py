"""Finite engineering checks over typed proposals and native observations."""

from typing import cast

from buildlens.domain.architecture_rules import glob_expression
from buildlens.domain.planning import (
    Assertion,
    Check,
    Draft,
    Family,
    Intent,
    Obligation,
    ProposedChange,
    Verdict,
    obligation_id,
    sequence,
)
from buildlens.domain.source import digest
from buildlens.domain.tools import Json

ASSERTIONS: dict[Family, tuple[str, str]] = {
    "interface": (
        "Construct old and proposed call inputs and identify consumers of the changed property.",
        "Assert supported binding and return behavior at affected consumers and boundaries.",
    ),
    "api": (
        "Exercise the affected request or response in old/new client and server combinations.",
        "Assert coexistence compatibility and require consumer migration before retirement.",
    ),
    "database": (
        "Use representative rows and every admitted application/schema combination across rollout.",
        "Assert the invariant, backfill completion, mixed-version behavior, and recovery.",
    ),
    "architecture": (
        "Resolve the changed dependency endpoints under the selected rule and edge class.",
        "Assert that the encoded dependency respects the owner rule in the touched scope.",
    ),
    "security": (
        "Exercise authorized and unauthorized subjects across the changed boundary.",
        "Assert denial and absence of protected effects or disclosure for unauthorized requests.",
    ),
    "other": (
        "Translate the requirement into an observable property and choose representative inputs.",
        "Demonstrate the expected behavior and its failure or boundary case.",
    ),
}


def _native_family(property_: str) -> Family:
    if property_.startswith(("api_", "endpoint_")):
        return "api"
    if property_.startswith(("orm_", "db_", "database_")):
        return "database"
    if property_ in {
        "signature",
        "declaration",
        "return_field",
        "integer_guard",
        "explicit_exceptions",
        "invocations",
    }:
        return "interface"
    return "other"


def _selector_matches(selector: str, target: str) -> bool | None:
    if not target.startswith("module:"):
        return None
    if selector.startswith("module:"):
        return target == selector
    if selector.startswith(("container:", "workspace:")):
        return None
    return bool(glob_expression(selector).match(target.removeprefix("module:")))


def _membership(group: object, key: str) -> bool | None:
    if not isinstance(group, list):
        return None
    flags = [_selector_matches(str(selector), key) for selector in group]
    return True if True in flags else None if None in flags else False


def _candidate_rule(rule: Json, change: ProposedChange) -> Verdict:
    if not change.dependency_target or not change.import_class:
        return "undetermined"
    if change.import_class not in cast(list[str], rule.get("classes", [])):
        return "undetermined"
    if rule.get("kind") == "forbid":
        left = _membership(rule.get("from"), change.target)
        right = _membership(rule.get("to"), change.dependency_target)
        if left is True and right is True:
            return "supported_violation"
        if left is True and right is False:
            return "supported_satisfaction"
    elif rule.get("kind") == "layers":
        layers = cast(list[object], rule.get("layers", []))
        left_layers = [_membership(group, change.target) for group in layers]
        right_layers = [_membership(group, change.dependency_target) for group in layers]
        if None not in left_layers + right_layers and (
            left_layers.count(True) == right_layers.count(True) == 1
        ):
            return (
                "supported_violation"
                if left_layers.index(True) > right_layers.index(True)
                else "supported_satisfaction"
            )
    return "undetermined"


def change_digest(change: ProposedChange) -> str:
    return digest(change.model_dump(mode="json"))


def _native_match(change: ProposedChange, report: Json, row: Json) -> bool:
    bindings = report.get("change_digests")
    if not isinstance(bindings, dict) or bindings.get(change.id) != change_digest(change):
        return False
    if row.get("locator") != report.get("locator") or (
        change.locator is not None and row.get("locator") != change.locator
    ):
        return False
    if change.target not in {row.get("entity"), row.get("old_entity")}:
        return False
    property_ = row.get("property")
    field = row.get("field")
    return change.property == property_ or (
        isinstance(property_, str)
        and isinstance(field, str)
        and change.property in {field, f"{property_}.{field}"}
    )


def derive(
    intent: Intent, draft: Draft, evidence: list[Json], analyses: list[Json]
) -> tuple[list[Obligation], dict[str, list[str]], list[Check], list[Assertion]]:
    obligations: dict[str, Obligation] = {}
    checks: list[Check] = []
    order: dict[str, list[str]] = {}
    observations = {str(item["id"]): item for item in evidence}
    requirements = {item.id: item for item in [*intent.requirements, *intent.constraints]}
    known = [
        Assertion(
            id=f"intent:{digest(item.id)[:32]}",
            text=item.text,
            classification="known",
            origin="developer",
        )
        for item in requirements.values()
        if item.origin == "developer_explicit"
    ]
    direct = {"artifact", "chunk", "catalog_fact", "architecture_edge", "flow_edge", "declaration"}
    for item in evidence:
        kind = str(item.get("kind"))
        if kind in direct:
            known.append(
                Assertion(
                    id=f"observed:{item['id']}",
                    text=str(
                        item.get("observation")
                        or f"Recorded {kind.replace('_', ' ')} in the selected producer scope."
                    )[:1200],
                    classification="known",
                    origin="producer",
                    evidence=[str(item["id"])],
                )
            )
    for claim in draft.claims:
        if set(claim.evidence) - observations.keys():
            checks.append(
                Check(code="INVALID_CITATION", status="supported_violation", subjects=[claim.id])
            )
            continue
        known.append(
            claim.model_copy(
                update={
                    "origin": "model",
                    "classification": (
                        "unknown"
                        if not claim.evidence or claim.classification == "unknown"
                        else "inferred"
                    ),
                }
            )
        )
    rules = [
        (item, rule)
        for item in analyses
        if item.get("tool") == "query_architecture"
        for rule in cast(list[Json], item.get("rules", []))
    ]

    def add(
        family: Family,
        target: str,
        property_: str,
        *,
        critical: bool,
        strategy: str | None = None,
        change: str | None = None,
        requirement: str | None = None,
        evidence_ids: list[str] | None = None,
        signals: list[Json] | None = None,
        consequences: list[str] | None = None,
        reason: str = "",
        discriminator: str = "",
    ) -> None:
        key = obligation_id(
            family,
            target,
            property_,
            strategy or "",
            change or "",
            requirement or "",
            discriminator,
        )
        setup, assertion = ASSERTIONS[family]
        subject = requirements[requirement].text[:600] if requirement else f"{target} ({property_})"
        witnesses = sorted(
            {
                str(observations[value].get("locator") or observations[value].get("key"))
                for value in evidence_ids or []
                if value in observations
                and (observations[value].get("locator") or observations[value].get("key"))
            }
        )[:3]
        setup = f"For {subject}: {setup}"
        assertion = (
            f"{assertion} Observed scope: {', '.join(witnesses)}." if witnesses else assertion
        )
        obligations[key] = Obligation(
            id=key,
            origin="derived",
            family=family,
            target=target,
            property=property_,
            setup=setup,
            assertion=assertion,
            status="unresolved",
            critical=critical,
            strategy=strategy,
            change=change,
            requirement=requirement,
            reason=reason or "VERIFICATION_TASK_REQUIRED",
            evidence=list(dict.fromkeys(evidence_ids or []))[:20],
            test_signals=(signals or [])[:12],
            consequences=(consequences or [])[:12],
        )

    for req in requirements.values():
        if req.hard:
            add(req.family, req.id, "requirement", critical=True, requirement=req.id)
    if any(item.family == "api" and item.hard for item in requirements.values()):
        witnessed: set[str] = set()
        for item in analyses:
            if item.get("tool") not in {"trace_flow", "query_architecture"}:
                continue
            edge_ids = {
                str(observations[value]["key"]): value
                for value in cast(list[str], item.get("evidence_ids", []))
                if value in observations
                and observations[value].get("kind") in {"flow_edge", "architecture_edge"}
            }
            for edge in cast(list[Json], item.get("relationships", [])):
                key = str(edge["key"])
                if (
                    edge.get("kind") != "calls_endpoint"
                    or key in witnessed
                    or len(witnessed) >= 12
                    or key not in edge_ids
                    or edge.get("tier") == "unknown"
                    or not edge.get("target")
                ):
                    continue
                witnessed.add(key)
                add(
                    "api",
                    str(edge["target"]),
                    "linked_consumer_compatibility",
                    critical=True,
                    evidence_ids=[edge_ids[key]],
                    discriminator=key,
                    reason="OBSERVED_CONSUMER_COMPATIBILITY_CHECK_REQUIRED",
                    consequences=[
                        f"Verify the modeled consumer {edge['source']} ({edge['tier']})."
                    ],
                )
    for item, rule in rules:
        if rule.get("status") != "supported_violation":
            continue
        ids = cast(list[str], item.get("evidence_ids", []))
        add(
            "architecture",
            str(rule["name"]),
            "observed_dependency",
            critical=True,
            evidence_ids=ids,
            reason="EXISTING_RULE_VIOLATION",
            discriminator=str(rule["version"]),
        )
        checks.append(
            Check(
                code="OBSERVED_ARCHITECTURE_RULE_VIOLATION",
                status="supported_violation",
                subjects=cast(list[str], rule["witnesses"]),
                evidence=ids,
            )
        )
    by_strategy = {strategy.id: strategy for strategy in draft.strategies}
    for item in analyses:
        if item.get("tool") != "analyze_impact":
            continue
        for row in cast(list[Json], item.get("changes", [])):
            property_ = str(row["property"])
            native_id = row.get("id")
            family = _native_family(property_)
            if family == "other":
                continue
            strategy = by_strategy.get(str(item.get("strategy")))
            targets: list[str | None] = (
                [change.id for change in strategy.changes if _native_match(change, item, row)]
                if strategy
                else [None]
            )
            if len(targets) > 1:
                targets = []
            for target in targets:
                signals = [
                    signal
                    for signal in cast(list[Json], item.get("tests", []))
                    if signal.get("origin") == native_id
                ]
                impacts = [
                    f"{finding.get('consequence')} at "
                    f"{finding.get('entity')} ({finding.get('locator')})"
                    for finding in cast(list[Json], item.get("findings", []))
                    if finding.get("origin") == native_id
                ]
                add(
                    family,
                    str(row.get("entity") or row.get("locator")),
                    property_,
                    critical=True,
                    strategy=cast(str | None, item.get("strategy")),
                    change=target,
                    evidence_ids=cast(list[str], item.get("evidence_ids", [])),
                    signals=signals,
                    consequences=impacts,
                    discriminator=str(native_id),
                    reason="QUALIFIED_CANDIDATE_OR_NATIVE_COMPARISON",
                )
    for strategy in draft.strategies:
        order[strategy.id], sequence_checks = sequence(strategy, intent.baseline)
        checks.extend(sequence_checks)
        changes_by_property: dict[tuple[str, str], list[str]] = {}
        planned_for_strategy: set[str] = set()
        for change in strategy.changes:
            changes_by_property.setdefault((change.target, change.property), []).append(change.id)
            for boundary in set(change.boundaries):
                changes_by_property.setdefault((boundary, "shared_boundary"), []).append(change.id)
            native_ids = [key for key in change.evidence if key in observations]
            compatible = any(
                item.get("tool") == "analyze_impact"
                and item.get("mode") == "hypothesis"
                and item.get("strategy") == strategy.id
                and any(
                    _native_match(change, item, native)
                    and sum(_native_match(peer, item, native) for peer in strategy.changes) == 1
                    for native in cast(list[Json], item.get("changes", []))
                )
                for item in analyses
            )
            add(
                change.family,
                change.target,
                change.property,
                strategy=strategy.id,
                change=change.id,
                critical=change.family != "other",
                evidence_ids=native_ids,
                reason="VERIFICATION_TASK_REQUIRED"
                if compatible
                else "PROPOSED_CHANGE_IMPACT_UNRESOLVED",
            )
            for item, row in rules:
                if change.family != "architecture":
                    continue
                verdict = _candidate_rule(cast(Json, row["rule"]), change)
                checks.append(
                    Check(
                        code="PROPOSED_ARCHITECTURE_RULE",
                        status=verdict,
                        strategy=strategy.id,
                        subjects=[change.id, str(row["name"])],
                        evidence=cast(list[str], item.get("evidence_ids", [])),
                    )
                )
        for task in strategy.tasks:
            for predicate in [*task.requires, *task.effects]:
                if predicate.kind in {"contract", "cohort", "schema", "invariant"}:
                    touching = changes_by_property.setdefault(
                        (predicate.target, "shared_boundary"), []
                    )
                    touching.extend(key for key in task.changes if key not in touching)
        for (target, property_), ids in changes_by_property.items():
            if len(ids) > 1:
                add(
                    "other",
                    target,
                    property_,
                    strategy=strategy.id,
                    critical=True,
                    discriminator="interacting",
                    reason="VERIFY_COMBINED_INTERMEDIATE_STATES",
                )
                checks.append(
                    Check(
                        code="INTERACTING_CHANGES",
                        status="undetermined",
                        strategy=strategy.id,
                        subjects=ids,
                    )
                )
        for task in strategy.tasks:
            for verification in task.verification:
                obligation = obligations.get(verification.obligation)
                if (
                    obligation
                    and task.phase != "implementation"
                    and obligation.strategy in {None, strategy.id}
                    and verification.target == obligation.target
                    and verification.property == obligation.property
                    and all(
                        value.strip()
                        for value in (verification.scope, verification.input, verification.expected)
                    )
                    and (not obligation.change or obligation.change in task.changes)
                    and (not obligation.requirement or obligation.requirement in task.requirements)
                    and obligation.reason != "PROPOSED_CHANGE_IMPACT_UNRESOLVED"
                ):
                    planned_for_strategy.add(obligation.id)
                    if obligation.strategy or strategy.id == draft.recommended:
                        obligation.status = "planned"
                        obligation.reason = ""
        for risk in strategy.risks:
            if risk.severity == "critical" and not risk.evidence:
                checks.append(
                    Check(
                        code="CRITICAL_RISK_BASIS_UNRESOLVED",
                        status="undetermined",
                        strategy=strategy.id,
                        subjects=[risk.title],
                    )
                )
        for obligation in obligations.values():
            if not obligation.critical or obligation.strategy not in {None, strategy.id}:
                continue
            checks.append(
                Check(
                    code="REQUIREMENT_VERIFICATION_COVERAGE"
                    if obligation.requirement
                    else "OBLIGATION_VERIFICATION_COVERAGE",
                    status="supported_satisfaction"
                    if obligation.id in planned_for_strategy
                    else "undetermined",
                    strategy=strategy.id,
                    subjects=[obligation.id],
                )
            )
    for item in draft.obligations:
        if item.id in obligations or set(item.evidence) - observations.keys():
            continue
        obligations[item.id] = item.model_copy(
            update={
                "origin": "model_proposed",
                "test_signals": [],
                "status": "conditional" if item.status == "planned" else item.status,
            }
        )
    return list(obligations.values()), order, checks, known


def assess(draft: Draft, obligations: list[Obligation], checks: list[Check]) -> list[Json]:
    """Show deterministic feasibility per strategy without aggregating tradeoffs into a score."""
    result: list[Json] = []
    for strategy in draft.strategies:
        violations = sorted(
            {
                item.code
                for item in checks
                if item.strategy in {None, strategy.id} and item.status == "supported_violation"
            }
        )
        unknowns = sorted(
            {
                item.code
                for item in checks
                if item.strategy in {None, strategy.id} and item.status == "undetermined"
            }
        )
        coverage = {
            subject
            for check in checks
            if check.strategy == strategy.id
            and check.code
            in {"REQUIREMENT_VERIFICATION_COVERAGE", "OBLIGATION_VERIFICATION_COVERAGE"}
            and check.status == "supported_satisfaction"
            for subject in check.subjects
        }
        blockers = [
            item.id
            for item in obligations
            if item.critical and item.strategy in {None, strategy.id} and item.id not in coverage
        ]
        status = (
            "incompatible"
            if violations
            else "conditional"
            if unknowns or blockers
            else ("eligible_for_review")
        )
        result.append(
            {
                "strategy": strategy.id,
                "status": status,
                "violations": violations,
                "unknowns": unknowns,
                "unresolved_obligations": blockers,
            }
        )
    return result
