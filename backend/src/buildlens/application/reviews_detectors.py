"""Deterministic review detectors, counterevidence and model hypothesis validation.

Detectors run first and natively. Each proposes a :class:`FindingDraft` with its mandatory
premises and any contrary witnesses; :func:`adjudicate` then evaluates premises and
counterevidence *before* any project policy applies:

* a contradicted premise or a proof-eligible contrary witness makes the claim
  ``unresolved_or_conflicting`` - a passing alternative never masks a conflict on the same
  required fact;
* common evidence lineage is collapsed and model, remote and memory text are never counted;
* a missing baseline is never a pass and disables introduction claims;
* a likely edited move can guide inspection but never independently proves a blocking defect.

API contracts are checked in ``reviews_contracts``. A rule that cannot be decided reports a named
gap in ``DetectorReport.evaluated``; it is never reported as satisfied.

The optional model pass receives only screened contracts, minimal paths and contrary evidence.
Every hypothesis must cite known reference IDs, propose a mechanism, a disconfirming check and
a remediation. Native code reacquires each cited fact; a false citation is rejected. A model
can never set proof, severity policy, access or publication.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from pathlib import PurePosixPath

from buildlens.application.module_resolution import ImportResolution
from buildlens.application.reviews_contracts import detect_api
from buildlens.application.reviews_facts import (
    STABLE,
    DetectorReport,
    ReviewFacts,
    anchor,
    baseline_premise,
    confidence,
    introduced,
    link,
    logical,
)
from buildlens.application.reviews_impact import SideGraph, is_test
from buildlens.application.reviews_matcher import kind_family
from buildlens.application.reviews_ports import DecisionNote, ScreenedContext
from buildlens.domain.architecture_rules import Rule, glob_expression
from buildlens.domain.reviews import (
    Anchor,
    Declaration,
    EvidenceClass,
    EvidenceLink,
    FindingDraft,
    GuardFact,
    ImportFact,
    Introduction,
    Premise,
)
from buildlens.domain.tools import Json

__all__ = [
    "DetectorReport",
    "ReviewFacts",
    "adjudicate",
    "compatible_kinds",
    "run_detectors",
    "screened_context",
    "validate_hypotheses",
]

NOT_DETERMINABLE = "NOT_DETERMINABLE:"
_CONFIG = frozenset({"config", "configuration", "settings", "options", "defaults", "conf"})
_ARCHITECTURE = "architecture.prohibited_dependency"


# ------------------------------------------------------------------ architecture


def _matches(selectors: Iterable[str], path: str) -> bool:
    for selector in selectors:
        if selector.startswith("module:"):
            if selector == "module:" + path:
                return True
        elif not selector.startswith(("container:", "workspace:")) and (
            glob_expression(selector).match(path)
        ):
            return True
    return False


def _import_class(fact: ImportFact, language: str) -> str:
    if fact.within is not None:
        return "deferred"
    if fact.condition == "type_only":
        return "type_level"
    if fact.condition == "guarded":
        return "conditional" if language == "python" else "deferred"
    return "elision_dependent" if language == "typescript" else "unconditional"


def _violation(rule: Rule, source: str, target: str) -> str | None:
    if rule.kind == "forbid":
        forbidden = _matches(rule.sources, source) and _matches(rule.targets, target)
        return "forbidden dependency" if forbidden else None
    layers = [index for index, layer in enumerate(rule.layers) if _matches(layer, source)]
    targets = [index for index, layer in enumerate(rule.layers) if _matches(layer, target)]
    return "layer order violated" if layers and targets and min(targets) < min(layers) else None


def _edges(graph: SideGraph) -> Iterable[tuple[str, str, ImportFact, ImportResolution]]:
    for source, found in sorted(graph.resolutions.items()):
        for fact, resolution in found:
            yield source, _import_class(fact, graph.files[source].language), fact, resolution


def _architecture_gaps(
    facts: ReviewFacts, rules: Sequence[Rule], paths: frozenset[str]
) -> list[str]:
    """Why a changed file cannot be shown to obey a rule. The names match the conformance report
    (``application/architecture_rules.py``)."""
    gaps: set[str] = set()
    known = facts.head_graph.binder.resolver.locators
    for rule in rules:
        selectors = [
            *rule.sources,
            *rule.targets,
            *(item for layer in rule.layers for item in layer),
        ]
        if any(item.startswith(("container:", "workspace:")) for item in selectors):
            gaps.add("SELECTOR_NOT_SUPPORTED_IN_REVIEW")
        for source in sorted(paths):
            governed = (
                _matches(rule.sources, source)
                if rule.kind == "forbid"
                else any(_matches(layer, source) for layer in rule.layers)
            )
            if not governed:
                continue
            if source in facts.unread_sources:
                gaps.add("FILE_UNSUPPORTED_LANGUAGE")
            elif source not in facts.head or facts.head[source].status != "parsed":
                gaps.add("FILE_NOT_ANALYZED")
        reachable: dict[str, set[str]] = {}
        for source, kind, _, resolution in _edges(facts.head_graph):
            if source not in paths or kind not in rule.classes:
                continue
            if source not in reachable:
                reachable[source] = {item for item in known if _violation(rule, source, item)}
            forbidden = reachable[source]
            if not forbidden:
                continue
            if resolution.status in {"unresolved", "ambiguous"}:
                if resolution.may_target(forbidden):
                    gaps.add("UNRESOLVED_IMPORTS")
            elif resolution.tier == "inferred" and resolution.may_target(forbidden):
                gaps.add("INFERRED_IMPORT_TARGET")
    return sorted(gaps)


def detect_architecture(facts: ReviewFacts, report: DetectorReport) -> None:
    rule_set = facts.rule_set
    if rule_set is None or not rule_set.rules:
        report.evaluated[_ARCHITECTURE] = "NO_OWNER_RULE_REVISION"
        return
    moved = {base: head for head, base in facts.renames.items()}

    def violations(graph: SideGraph, names: Mapping[str, str]) -> dict[tuple[str, str, str], str]:
        found: dict[tuple[str, str, str], str] = {}
        for source, kind, _, resolution in _edges(graph):
            if resolution.status != "resolved" or resolution.locator is None:
                continue
            left = names.get(source, source)
            right = names.get(resolution.locator, resolution.locator)
            for rule in rule_set.rules:
                condition = _violation(rule, left, right) if kind in rule.classes else None
                if condition and left != right:
                    found[(rule.name, left, right)] = condition
        return found

    uncertain = {
        (source, resolution.locator)
        for source, _, _, resolution in _edges(facts.head_graph)
        if resolution.tier != "derived"
    }
    before = violations(facts.base_graph, moved)
    after = violations(facts.head_graph, {})
    items = sorted(after.items(), key=lambda item: (item[0] in before, item[0]))
    for (name, source, target), condition in items[: facts.limits.architecture_paths]:
        existed = (name, source, target) in before
        source_covered = (
            facts.base_path(source) in facts.base or facts.base_path(source) not in facts.base_paths
        )
        report.drafts.append(
            FindingDraft(
                rule="architecture.prohibited_dependency",
                family="architecture",
                logical_anchor=f"edge:{source}->{target}"[:600],
                affected_contract=f"architecture-rule:{name}",
                failure_condition=condition,
                root_anchor=f"edge:{source}->{target}"[:600],
                after=Anchor(revision=facts.comparison.head.identifier, path=source),
                affected=(Anchor(revision=facts.comparison.head.identifier, path=target),),
                triggering=f"{source} imports {target}"[:400],
                expected=f"Owner rule '{name}' (revision {rule_set.version}) holds",
                observed="Dependency violates the rule in the candidate",
                introduced="pre_existing" if existed else introduced(facts),
                severity="medium",
                proposed_class="demonstrated",
                match_confidence="exact",
                premises=(
                    baseline_premise(facts),
                    Premise(name="same_rule_revision_both_sides", status="satisfied"),
                    Premise(
                        name="resolved_dependency",
                        status="unresolved" if (source, target) in uncertain else "satisfied",
                        reason="INFERRED_IMPORT_TARGET" if (source, target) in uncertain else None,
                    ),
                    Premise(
                        name="source_covered_both_sides",
                        status="satisfied" if source_covered else "unresolved",
                        reason=None if source_covered else "BASE_SIDE_UNANALYZED",
                    ),
                ),
                evidence=(
                    link(
                        "native_witness",
                        f"head:edge:{source}->{target}",
                        rule_set.digest,
                        proof=True,
                        detail={
                            "rule": name,
                            "rule_set_version": rule_set.version,
                            "rule_set_digest": rule_set.digest,
                        },
                    ),
                ),
                uncertainty=("RULE_VIOLATION_NOT_RUNTIME_FAILURE",),
                correction="Remove the dependency or route it through an allowed layer",
                verification="Re-evaluate the same rule revision on both sides",
            )
        )
    gaps = _architecture_gaps(facts, rule_set.rules, facts.changed_paths)
    if len(items) > facts.limits.architecture_paths:
        gaps.append("REVIEW_ARCHITECTURE_CAP")
    report.evaluated[_ARCHITECTURE] = (
        (NOT_DETERMINABLE + ",".join(gaps))[:200] if gaps else "evaluated"
    )


# ------------------------------------------------------------------ persistence and config


_MIGRATIONS = frozenset({"alembic", "migrations", "versions"})


def detect_persistence(facts: ReviewFacts, report: DetectorReport) -> None:
    for path, head in facts.head.items():
        base = facts.base.get(facts.base_path(path))
        added = sorted(set(head.operations) - set(base.operations if base else ()))
        if not added or is_test(path):
            continue
        data = set(added) - {"drop_constraint"}
        # SQL text outside a migration may well drop its own scratch tables.
        migration = bool(set(added) - {"execute_drop_sql"}) or bool(
            _MIGRATIONS & set(PurePosixPath(path).parts)
        )
        report.drafts.append(
            FindingDraft(
                rule="persistence.destructive_migration",
                family="persistence",
                logical_anchor=f"file:{path}"[:600],
                affected_contract="persistent-schema",
                failure_condition="destructive schema operation added",
                root_anchor=f"file:{path}"[:600],
                after=Anchor(revision=facts.comparison.head.identifier, path=path),
                triggering="Added operations: " + ", ".join(added),
                expected="Schema changes preserve retained data",
                observed="A statement run outside a migration removes a table or its rows"
                if not migration
                else "The upgrade removes stored data"
                if data
                else "The upgrade removes a constraint without replacing it",
                introduced=introduced(facts),
                severity="high" if data and migration else "medium",
                proposed_class="supported_risk",
                match_confidence="exact",
                premises=(baseline_premise(facts),),
                evidence=(
                    link(
                        "snapshot_fact",
                        f"operations:{path}",
                        head.fingerprint,
                        proof=False,
                        detail={"operations": list(added)},
                    ),
                ),
                uncertainty=("DATA_LOSS_NOT_ESTABLISHED", "DEPLOYMENT_ORDER_UNASSESSED"),
                correction="Confirm a backup, a populated-data refusal or an expand-contract step",
                verification="Run the migration round trip against populated disposable data",
            )
        )
    report.evaluated["persistence.destructive_migration"] = "evaluated"


def _is_setting(item: Declaration) -> bool:
    words = set((item.parent or "").lower().replace(".", " ").replace("_", " ").split())
    if item.parent and any(item.parent.lower().endswith(name) for name in _CONFIG):
        return True
    parts = {part.lower() for part in PurePosixPath(item.path).with_suffix("").parts[-2:]}
    return bool((words | parts) & _CONFIG)


def detect_values(facts: ReviewFacts, report: DetectorReport) -> None:
    """Changed defaults of settings, and changed values of module constants."""
    for base_key, head_key in facts.matches.head_for_base.items():
        before, after = facts.base_decls[base_key], facts.head_decls[head_key]
        if before.role != "value" or before.value == after.value or is_test(after.path):
            continue
        if before.value is None or after.value is None or after.name.endswith("VERSION"):
            continue
        setting = _is_setting(after)
        if not setting and before.kind != "constant":
            continue
        readers = len(facts.head_graph.callers.get(head_key, set()))
        report.drafts.append(
            FindingDraft(
                rule="configuration.default_changed" if setting else "behavior.constant_changed",
                family="configuration" if setting else "behavior",
                logical_anchor=logical(after),
                affected_contract=f"default:{after.qualified_name}"[:300],
                failure_condition="configuration default changed"
                if setting
                else "constant value changed",
                root_anchor=f"declaration:{base_key}",
                before=anchor(before, facts.comparison.base.identifier),
                after=anchor(after, facts.comparison.head.identifier),
                triggering="Default value changed" if setting else "Constant value changed",
                expected="Deployments relying on the previous default are unaffected"
                if setting
                else "Behavior bound to the previous value is intended to change",
                observed=f"{before.value[:120]} -> {after.value[:120]}",
                introduced=introduced(facts),
                severity="medium" if setting else "low",
                proposed_class="supported_risk",
                match_confidence=confidence(facts.kind(base_key)),
                premises=(baseline_premise(facts),),
                evidence=(
                    link(
                        "snapshot_fact",
                        f"default:{base_key}->{head_key}",
                        before.exact_digest,
                        after.exact_digest,
                        proof=False,
                        detail={"resolved_readers": readers},
                    ),
                ),
                uncertainty=("DOWNSTREAM_READERS_UNASSESSED",),
                correction="Document the new value or keep the previous one",
                verification="Check every reader of this value",
            )
        )
    report.evaluated["configuration.default_changed"] = "evaluated"


# ------------------------------------------------------------------ security and behavior


def _covered(check: GuardFact, others: Iterable[GuardFact]) -> bool:
    """Every reason for rejection still rejects: present, or implied by a wider reason."""
    remaining = list(others)
    for field in ("atoms", "positional"):
        old = [set(item) for item in getattr(check, field)]
        new = [set(item) for other in remaining for item in getattr(other, field)]
        if old and all(any(wider <= item for wider in new) for item in old):
            return True
    return False


def _neighbours(facts: ReviewFacts, head_key: str) -> list[str]:
    found = set(facts.head_graph.callers.get(head_key, set()))
    found |= {callee for callee, callers in facts.head_graph.callers.items() if head_key in callers}
    return sorted(node for node in found if node in facts.head_decls)


def _security_decorators(item: Declaration) -> set[str]:
    words = ("auth", "login", "permission", "role", "admin", "csrf", "valid", "scope")
    return {name for name in item.decorators if any(word in name.lower() for word in words)}


def detect_security(facts: ReviewFacts, report: DetectorReport) -> None:
    for base_key, head_key in facts.matches.head_for_base.items():
        kind = facts.kind(base_key)
        before, after = facts.base_decls[base_key], facts.head_decls[head_key]
        if kind in STABLE or before.role != "callable" or is_test(after.path):
            continue
        removed = [item for item in before.checks if not _covered(item, after.checks)]
        decorators = _security_decorators(before) - _security_decorators(after)
        if not removed and not decorators:
            continue
        elsewhere = [
            node
            for node in _neighbours(facts, head_key)
            if removed and all(_covered(item, facts.head_decls[node].checks) for item in removed)
        ]
        topics = sorted({item.topic for item in removed} | ({"decorator"} if decorators else set()))
        heuristic = confidence(kind) != "exact"
        report.drafts.append(
            FindingDraft(
                rule="security.guard_removed",
                family="security",
                logical_anchor=logical(after),
                affected_contract=f"guard:{after.qualified_name}"[:300],
                failure_condition="guard removed" if removed else "decorator removed",
                root_anchor=f"declaration:{base_key}",
                before=anchor(before, facts.comparison.base.identifier),
                after=anchor(after, facts.comparison.head.identifier),
                triggering=f"Removed checks: {', '.join(topics)}",
                expected="Inputs reaching this declaration stay checked",
                observed="The local check is absent in the candidate",
                introduced=introduced(facts),
                severity="medium",
                proposed_class="supported_risk",
                match_confidence=confidence(kind),
                premises=(
                    baseline_premise(facts),
                    Premise(
                        name="not_enforced_elsewhere",
                        status="contradicted" if elsewhere else "unresolved",
                        reason="GUARD_FOUND_NEARBY" if elsewhere else "ENFORCEMENT_UNSEARCHED",
                    ),
                ),
                contrary=tuple(
                    link("counterevidence", f"head:guard:{node}", facts.project, proof=True)
                    for node in elsewhere[:8]
                ),
                evidence=(
                    link(
                        "snapshot_fact",
                        f"guards:{base_key}->{head_key}",
                        before.exact_digest,
                        after.exact_digest,
                        proof=False,
                        detail={"topics": list(topics), "decorators": sorted(decorators)[:16]},
                    ),
                ),
                uncertainty=("CHECK_MAY_BE_ENFORCED_ELSEWHERE",)
                + (("EDITED_MOVE_HEURISTIC",) if heuristic else ()),
                correction="Restore the check or show where it is enforced",
                verification="Exercise the declaration with a rejected input on both sides",
            )
        )
    report.evaluated["security.guard_removed"] = "evaluated"


def _telling(literal: str) -> bool:
    """A literal that can change behavior by itself: a number, a flag or a short token."""
    return len(literal) <= 40 and " " not in literal and literal not in {"None", "''", '""'}


def detect_behavior(facts: ReviewFacts, report: DetectorReport) -> None:
    for base_key, head_key in facts.matches.head_for_base.items():
        kind = facts.kind(base_key)
        before, after = facts.base_decls[base_key], facts.head_decls[head_key]
        if kind in STABLE or before.role != "callable" or is_test(after.path):
            continue
        removed = sorted(set(before.raises) - set(after.raises))
        added = sorted(set(after.raises) - set(before.raises))
        old, new = Counter(before.literals), Counter(after.literals)
        dropped = [item for item in (old - new).elements() if _telling(item)]
        gained = [item for item in (new - old).elements() if _telling(item)]
        common = {
            "logical_anchor": logical(after),
            "root_anchor": f"declaration:{base_key}",
            "before": anchor(before, facts.comparison.base.identifier),
            "after": anchor(after, facts.comparison.head.identifier),
            "introduced": introduced(facts),
            "proposed_class": "supported_risk",
            "match_confidence": confidence(kind),
            "premises": (baseline_premise(facts),),
        }
        digests = (before.exact_digest, after.exact_digest)
        if removed or added:
            report.drafts.append(
                FindingDraft(
                    rule="behavior.error_path_changed",
                    family="behavior",
                    affected_contract=f"errors:{after.qualified_name}"[:300],
                    failure_condition="raised error types changed",
                    triggering=f"Raised types: -{','.join(removed)[:150]} +{','.join(added)[:150]}",
                    expected="Callers handle every raised type",
                    observed="The error path differs from the baseline",
                    severity="medium",
                    evidence=(
                        link(
                            "snapshot_fact", f"raises:{base_key}->{head_key}", *digests, proof=False
                        ),
                    ),
                    uncertainty=("HANDLERS_UNASSESSED",),
                    correction="Confirm callers handle the new error path",
                    verification="Test the failing input against each caller",
                    **common,
                )
            )
        # One value replaced by one other; anything wider is an edited function, not a constant.
        if len(dropped) == len(gained) == 1:
            report.drafts.append(
                FindingDraft(
                    rule="behavior.constant_changed",
                    family="behavior",
                    affected_contract=f"constants:{after.qualified_name}"[:300],
                    failure_condition="literal value changed",
                    triggering="A literal value changed",
                    expected="Behavior bound to the previous value is intended to change",
                    observed=f"{dropped[0]} -> {gained[0]}",
                    severity="low",
                    evidence=(
                        link(
                            "snapshot_fact",
                            f"literals:{base_key}->{head_key}",
                            *digests,
                            proof=False,
                        ),
                    ),
                    uncertainty=("BEHAVIORAL_EFFECT_UNPROVEN",),
                    correction="Confirm the new value is intended",
                    verification="Test behavior that depends on the changed value",
                    **common,
                )
            )
    report.evaluated["behavior.error_path_changed"] = "evaluated"
    report.evaluated["behavior.constant_changed"] = "evaluated"


# ------------------------------------------------------------------ tests and execution


def detect_tests(facts: ReviewFacts, report: DetectorReport) -> None:
    if not facts.paired:
        report.evaluated["tests.paired_regression"] = "NO_PAIRED_EXECUTION_EVIDENCE"
        return
    for check in facts.paired:
        if check.candidate != "violated":
            continue
        comparable = check.comparable and check.baseline != "unavailable"
        if not check.comparable:
            proposed: EvidenceClass = "unresolved_or_conflicting"
            introduced: Introduction = "unknown"
        elif check.baseline == "satisfied" and facts.baseline:
            proposed, introduced = "demonstrated", "introduced"
        elif check.baseline == "violated":
            proposed, introduced = "supported_risk", "pre_existing"
        else:
            proposed, introduced = "supported_risk", "unknown"
        report.drafts.append(
            FindingDraft(
                rule="tests.paired_regression",
                family="tests",
                logical_anchor=f"requirement:{check.requirement[:200]}",
                affected_contract=f"requirement:{check.requirement[:200]}",
                failure_condition="requirement violated in candidate",
                root_anchor=f"requirement:{check.requirement[:200]}",
                after=Anchor(revision=facts.comparison.head.identifier, path=check.path or "")
                if check.path
                else None,
                triggering=f"Paired check for {check.requirement[:200]}",
                expected="Baseline and candidate both satisfy the requirement",
                observed=f"baseline {check.baseline}, candidate {check.candidate}",
                introduced=introduced,
                severity="high",
                proposed_class=proposed,
                match_confidence="exact",
                premises=(
                    baseline_premise(facts),
                    Premise(
                        name="comparable_conditions",
                        status="satisfied" if comparable else "unresolved",
                        reason=None if comparable else "ENVIRONMENT_NOT_COMPARABLE",
                    ),
                ),
                evidence=(
                    link(
                        "paired_check" if check.baseline != "unavailable" else "observed_failure",
                        check.receipt,
                        check.environment,
                        proof=comparable,
                    ),
                ),
                uncertainty=() if comparable else ("OBSERVED_FAILURE_DOES_NOT_PROVE_INTRODUCTION",),
                correction="Fix the regression or update the requirement explicitly",
                verification="Repeat the paired check under the same environment",
            )
        )
    report.evaluated["tests.paired_regression"] = (
        "evaluated"
        if all(
            item.comparable and "unavailable" not in (item.baseline, item.candidate)
            for item in facts.paired
        )
        else "NOT_DETERMINABLE:INCOMPLETE_OR_CONFLICTING_PAIR"
    )


# ------------------------------------------------------------------ history and conventions


def annotate_history(
    drafts: list[FindingDraft], notes: Sequence[DecisionNote]
) -> list[FindingDraft]:
    """Memory explains intent. It is attached as non-proof context and never changes class or
    enforcement; only a mandatory published rule enforces."""
    if not notes:
        return drafts
    result: list[FindingDraft] = []
    for draft in drafts:
        paths = {anchor.path for anchor in (draft.before, draft.after) if anchor is not None}
        related = [note for note in notes if paths & set(note.paths)][:4]
        if not related:
            result.append(draft)
            continue
        links = tuple(
            link(
                "memory_note",
                note.reference,
                note.summary[:200],
                proof=False,
                detail={"summary": note.summary[:200]},
            )
            for note in related
        )
        result.append(draft.model_copy(update={"evidence": draft.evidence + links}))
    return result


def run_detectors(facts: ReviewFacts, renames: Mapping[str, str] | None = None) -> DetectorReport:
    """``renames`` is for callers that build ``ReviewFacts`` without it."""
    if renames and not facts.renames:
        facts.renames = dict(renames)
    report = DetectorReport()
    detect_api(facts, report)
    detect_architecture(facts, report)
    detect_persistence(facts, report)
    detect_values(facts, report)
    detect_security(facts, report)
    detect_behavior(facts, report)
    detect_tests(facts, report)
    report.drafts = annotate_history(report.drafts, facts.notes)
    return report


# ------------------------------------------------------------------ adjudication


def independent_roots(links: Iterable[EvidenceLink]) -> int:
    """Distinct proof-eligible lineages. Repeated explanations, model text and external text
    are never counted."""
    return len({link.lineage for link in links if link.proof_eligible})


def adjudicate(draft: FindingDraft) -> tuple[EvidenceClass, int, tuple[str, ...], str | None]:
    """``(class, independent roots, uncertainty, diagnostic)`` after premises and
    counterevidence. Evaluated before any project policy."""
    roots = independent_roots(draft.evidence)
    uncertainty = list(draft.uncertainty)
    contradicted = [p for p in draft.premises if p.status == "contradicted"]
    unresolved = [p for p in draft.premises if p.status == "unresolved"]
    contrary = [link for link in draft.contrary if link.proof_eligible]
    if contradicted or contrary:
        return (
            "unresolved_or_conflicting",
            roots,
            tuple(uncertainty) + tuple("PREMISE_CONTRADICTED:" + p.name for p in contradicted),
            None,
        )
    if draft.proposed_class == "unresolved_or_conflicting":
        return "unresolved_or_conflicting", roots, tuple(uncertainty), None
    if not draft.evidence:
        return "unsupported", 0, tuple(uncertainty), "NO_SUPPORTING_EVIDENCE"
    if all(
        link.kind in {"model_hypothesis", "remote_observation", "memory_note"}
        for link in draft.evidence
    ):
        return "unsupported", 0, tuple(uncertainty), "ONLY_NON_PROOF_TEXT"
    if draft.proposed_class == "demonstrated":
        paired = draft.basis == "binding" or draft.match_confidence == "exact"
        if roots >= 1 and not unresolved and paired:
            return "demonstrated", roots, tuple(uncertainty), None
        reasons = ["PREMISE_UNRESOLVED:" + p.name for p in unresolved]
        if not paired:
            reasons.append(
                "EDITED_MOVE_NEVER_SOLE_PROOF"
                if draft.match_confidence == "heuristic"
                else "CORRESPONDENCE_UNPROVEN"
            )
        if roots < 1:
            reasons.append("NO_NATIVE_WITNESS")
        return "supported_risk", roots, tuple(uncertainty + reasons), None
    return draft.proposed_class, roots, tuple(uncertainty), None


# ------------------------------------------------------------------ model pass


def screened_context(facts: ReviewFacts, drafts: Sequence[FindingDraft]) -> ScreenedContext:
    """Contracts and minimal paths only: no source text, no secrets, no remote prose."""
    changed = [
        key for key in (*facts.base_decls, *facts.head_decls) if facts.kind(key) not in STABLE
    ][:64]
    contracts: list[Json] = []
    for key in changed:
        item = facts.head_decls.get(key) or facts.base_decls[key]
        contracts.append(
            {
                "id": key,
                "side": item.side,
                "path": item.path,
                "name": item.qualified_name,
                "kind": item.kind,
                "exported": item.exported,
                "parameters": [p.model_dump(mode="json") for p in item.parameters or ()],
                "returns": item.returns,
                "match": facts.kind(key),
            }
        )
    witnesses = [
        path
        for group in (facts.base_traversal.witnesses, facts.head_traversal.witnesses)
        for items in group.values()
        for path in items
    ]
    paths: list[Json] = [
        {
            "id": f"{w.side}:{w.nodes[0]}->{w.changed}",
            "nodes": list(w.nodes),
            "edges": list(w.edges),
        }
        for w in witnesses
    ][:64]
    contrary: list[Json] = [
        {"rule": draft.rule, "reference": link.reference}
        for draft in drafts
        for link in draft.contrary
    ][:32]
    references = frozenset(
        [str(item["id"]) for item in contracts] + [str(item["id"]) for item in paths]
    )
    hunks: list[Json] = [{"path": row.path, "status": "changed"} for row in facts.head.values()][
        :64
    ]
    return ScreenedContext(
        tuple(hunks), tuple(contracts), tuple(paths), tuple(contrary), references
    )


def validate_hypotheses(
    facts: ReviewFacts, context: ScreenedContext, hypotheses: Sequence[Json]
) -> tuple[list[FindingDraft], list[Json]]:
    """Accepted hypotheses become advisory drafts; rejected ones are bounded diagnostics."""
    accepted: list[FindingDraft] = []
    rejected: list[Json] = []
    for index, item in enumerate(hypotheses[:16]):
        if not isinstance(item, dict):
            rejected.append({"index": index, "reason": "HYPOTHESIS_MALFORMED"})
            continue
        references = item.get("references")
        mechanism, check, remedy = (
            item.get("mechanism"),
            item.get("disconfirming_check"),
            item.get("remediation"),
        )
        cited_anchor = item.get("anchor")
        if not (
            isinstance(references, list)
            and references
            and len(references) <= 16
            and all(isinstance(ref, str) for ref in references)
            and all(
                isinstance(text, str) and 1 <= len(text) <= 400
                for text in (mechanism, check, remedy)
            )
            and isinstance(cited_anchor, str)
        ):
            rejected.append({"index": index, "reason": "HYPOTHESIS_MALFORMED"})
            continue
        cited = [*references, cited_anchor]
        if any(ref not in context.references for ref in cited):
            rejected.append({"index": index, "reason": "FALSE_CITATION"})
            continue
        target = facts.head_decls.get(cited_anchor) or facts.base_decls.get(cited_anchor)
        if target is None:
            rejected.append({"index": index, "reason": "ANCHOR_NOT_REACQUIRED"})
            continue
        accepted.append(
            FindingDraft(
                rule="model.hypothesis",
                family="model",
                logical_anchor=f"{target.language}:{target.qualified_name}",
                affected_contract=f"hypothesis:{target.qualified_name}",
                failure_condition="model hypothesis",
                root_anchor=f"declaration:{target.key}",
                after=anchor(target, facts.comparison.head.identifier),
                triggering="Model hypothesis (validated citations)",
                expected=str(check)[:400],
                observed=str(mechanism)[:400],
                introduced="unknown",
                severity="low",
                proposed_class="supported_risk",
                match_confidence="none",
                evidence=(
                    link("model_hypothesis", f"hypothesis:{index}", mechanism, proof=False),
                    *(
                        link("snapshot_fact", f"reacquired:{ref}", ref, proof=False)
                        for ref in references[:8]
                    ),
                ),
                uncertainty=("MODEL_HYPOTHESIS_UNVERIFIED",),
                correction=str(remedy)[:400],
                verification=str(check)[:400],
            )
        )
    return accepted, rejected


def compatible_kinds(left: Declaration, right: Declaration) -> bool:
    return kind_family(left.kind) == kind_family(right.kind)
