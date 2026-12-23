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

The optional model pass receives only screened contracts, minimal paths and contrary evidence.
Every hypothesis must cite known reference IDs, propose a mechanism, a disconfirming check and
a remediation. Native code reacquires each cited fact; a false citation is rejected. A model
can never set proof, severity policy, access or publication.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from buildlens.application.reviews_impact import SideGraph, Traversal
from buildlens.application.reviews_matcher import MatchResult, kind_family
from buildlens.application.reviews_ports import DecisionNote, PairedCheck, ScreenedContext
from buildlens.domain.architecture_rules import RuleSet, glob_expression
from buildlens.domain.reviews import (
    RULES,
    Anchor,
    CallSite,
    Declaration,
    EvidenceClass,
    EvidenceLink,
    FileFacts,
    FindingDraft,
    FrozenComparison,
    Introduction,
    MatchConfidence,
    Premise,
    ReviewLimits,
    Severity,
    WitnessPath,
    lineage,
)
from buildlens.domain.tools import Json

_EXACT_PAIRS = frozenset({"stable_identity", "exact_subtree_move"})
_HEURISTIC_PAIRS = frozenset({"edited_move"})
_STABLE = frozenset({"unchanged", "exact_move"})
_CONFIG_PARENTS = ("settings", "config", "configuration", "options")


@dataclass
class ReviewFacts:
    project: str
    comparison: FrozenComparison
    base: Mapping[str, FileFacts]
    head: Mapping[str, FileFacts]
    matches: MatchResult
    base_graph: SideGraph
    head_graph: SideGraph
    base_traversal: Traversal
    head_traversal: Traversal
    rule_set: RuleSet | None
    paired: Sequence[PairedCheck] = ()
    notes: Sequence[DecisionNote] = ()
    limits: ReviewLimits = field(default_factory=ReviewLimits)
    changed_paths: frozenset[str] = frozenset()
    """Head-side paths that differ from the baseline (manifest rows)."""
    base_paths: frozenset[str] = frozenset()
    """Every path present in the baseline tree (analyzed or not)."""

    def __post_init__(self) -> None:
        self.base_decls = {
            item.key: item for facts in self.base.values() for item in facts.declarations
        }
        self.head_decls = {
            item.key: item for facts in self.head.values() for item in facts.declarations
        }

    @property
    def baseline(self) -> bool:
        return self.comparison.introduction_claims

    def counterpart(self, key: str) -> Declaration | None:
        head = self.matches.head_for_base.get(key)
        if head is not None:
            return self.head_decls.get(head)
        base = self.matches.base_for_head.get(key)
        return self.base_decls.get(base) if base is not None else None

    def kind(self, key: str) -> str:
        return self.matches.kinds.get(key, "added" if key in self.head_decls else "removed")

    def head_unchanged(self, key: str) -> bool:
        """A head node whose declaration (or file) did not change in this comparison."""
        if key.startswith("file:"):
            return key[5:] in self.head and key[5:] not in self.changed_paths
        return self.kind(key) in _STABLE


@dataclass
class DetectorReport:
    drafts: list[FindingDraft] = field(default_factory=list)
    evaluated: dict[str, str] = field(default_factory=dict)
    """rule ID -> ``evaluated`` or a bounded reason it could not be evaluated."""


def _anchor(item: Declaration | None, revision: str | None) -> Anchor | None:
    if item is None:
        return None
    return Anchor(
        revision=revision,
        path=item.path,
        line=item.line,
        end_line=item.end_line,
        declaration=item.key,
    )


def _link(
    kind: str, reference: str, *parts: object, proof: bool, detail: Json | None = None
) -> EvidenceLink:
    return EvidenceLink(
        kind=kind,
        reference=reference[:300],
        lineage=lineage(kind, reference, *parts),
        proof_eligible=proof,
        detail=detail or {},
    )


def _introduced(facts: ReviewFacts) -> Introduction:
    return "introduced" if facts.baseline else "unknown"


def _baseline_premise(facts: ReviewFacts) -> Premise:
    return Premise(
        name="baseline_available",
        status="satisfied" if facts.baseline else "unresolved",
        reason=None if facts.baseline else "BASELINE_MISSING_OR_REMOTE",
    )


def _confidence(kind: str) -> MatchConfidence:
    if kind in _EXACT_PAIRS or kind in _STABLE:
        return "exact"
    if kind in _HEURISTIC_PAIRS:
        return "heuristic"
    return "none"


def _raise(severity: Severity, steps: int) -> Severity:
    order: list[Severity] = ["low", "medium", "high", "critical"]
    return order[max(0, min(3, order.index(severity) + steps))]


def _sites_compatible(site: CallSite, item: Declaration) -> str | None:
    """``None`` when compatible, else a normalized incompatibility condition."""
    params = item.parameters
    if params is None or site.star:
        return None
    positional = [p for p in params if p.kind == "positional"]
    varargs = any(p.kind == "var_positional" for p in params)
    varkw = any(p.kind == "var_keyword" for p in params)
    names = {p.name for p in params if p.kind in {"positional", "keyword_only"}}
    required = [p for p in positional if p.required]
    supplied = site.positional + sum(1 for k in site.keywords if k in {p.name for p in positional})
    if site.positional > len(positional) and not varargs:
        return "too many positional arguments"
    if supplied < len(required):
        return "missing required argument"
    if any(k not in names for k in site.keywords) and not varkw:
        return "unknown keyword argument"
    missing_kw = [
        p for p in params if p.kind == "keyword_only" and p.required and p.name not in site.keywords
    ]
    if missing_kw:
        return "missing required keyword argument"
    return None


# ------------------------------------------------------------------ API and callers


def detect_api(facts: ReviewFacts, report: DetectorReport) -> None:
    revision_base = facts.comparison.base.identifier
    revision_head = facts.comparison.head.identifier
    witnesses = facts.base_traversal.witnesses
    for key, item in facts.base_decls.items():
        kind = facts.kind(key)
        if kind not in {"removed", "ambiguous", "split"} or item.role == "value":
            continue
        callers: list[tuple[str, WitnessPath]] = []
        for path in witnesses.get(key, []):
            caller = path.nodes[0]
            if len(path.nodes) != 2:
                continue
            head_caller = (
                facts.matches.head_for_base.get(caller)
                if not caller.startswith("file:")
                else caller
                if caller[5:] in facts.head
                else None
            )
            if head_caller is None or not facts.head_unchanged(head_caller):
                continue
            unresolved = facts.head_graph.unresolved.get(head_caller, set())
            if any(name.rsplit(".", 1)[-1] == item.name for name in unresolved) or (
                head_caller.startswith("file:")
                and any(item.name in imp.names for imp in facts.head[head_caller[5:]].imports)
            ):
                callers.append((head_caller, path))
        if not callers and not item.exported:
            continue
        uncertain = kind in {"ambiguous", "split"}
        premises = [
            _baseline_premise(facts),
            Premise(
                name="no_replacement",
                status="unresolved" if uncertain else "satisfied",
                reason="UNCERTAIN_CORRESPONDENCE" if uncertain else None,
            ),
            Premise(
                name="static_binding",
                status="satisfied" if callers else "unresolved",
                reason=None if callers else "CONSUMERS_UNASSESSED",
            ),
        ]
        evidence = [
            _link(
                "native_witness",
                f"{path.side}:{caller}->{key}",
                facts.project,
                proof=True,
                detail={"caller": caller, "edges": list(path.edges)},
            )
            for caller, path in callers[:8]
        ] + [_link("snapshot_fact", f"removed:{key}", item.exact_digest, proof=False)]
        severity: Severity = RULES["api.removed_declaration"].default_severity
        if not callers:
            severity = "medium"
        report.drafts.append(
            FindingDraft(
                rule="api.removed_declaration",
                family="api",
                logical_anchor=f"{item.language}:{item.qualified_name}",
                affected_contract=f"declaration:{item.qualified_name}",
                failure_condition="removed declaration still referenced"
                if callers
                else "public declaration removed",
                root_anchor=f"declaration:{key}",
                before=_anchor(item, revision_base),
                after=None,
                affected=tuple(
                    Anchor(
                        revision=revision_head,
                        path=facts.head_graph.owner(caller) or "",
                        declaration=caller if not caller.startswith("file:") else None,
                    )
                    for caller, _ in callers[:32]
                ),
                triggering=f"{item.qualified_name} is absent from the candidate",
                expected="Every resolved caller keeps a valid binding",
                observed=f"{len(callers)} unchanged caller(s) still reference it"
                if callers
                else "Public declaration removed; external consumers are unassessed",
                introduced=_introduced(facts),
                severity=severity,
                proposed_class="demonstrated" if callers else "supported_risk",
                match_confidence="none" if not uncertain else "heuristic",
                premises=tuple(premises),
                evidence=tuple(evidence),
                uncertainty=(("UNCERTAIN_CORRESPONDENCE",) if uncertain else ())
                + (("DYNAMIC_DISPATCH_UNASSESSED",)),
                correction="Restore the declaration or update every caller in the same change",
                verification="Re-run the review; resolve each listed caller against the candidate",
                witnesses=tuple(path for _, path in callers[:8]),
            )
        )
    report.evaluated["api.removed_declaration"] = "evaluated"

    for base_key, head_key in facts.matches.head_for_base.items():
        kind = facts.kind(base_key)
        if kind not in _EXACT_PAIRS | _HEURISTIC_PAIRS:
            continue
        before, after = facts.base_decls[base_key], facts.head_decls[head_key]
        if before.role != "callable" or before.parameters is None or after.parameters is None:
            continue
        incompatible: list[tuple[str, CallSite, str]] = []
        for caller in sorted(facts.head_graph.callers.get(head_key, set())):
            if not facts.head_unchanged(caller):
                continue
            for site in facts.head_graph.sites.get((head_key, caller), []):
                before_ok = _sites_compatible(site, before) is None
                condition = _sites_compatible(site, after)
                if condition is not None and before_ok:
                    incompatible.append((caller, site, condition))
        removed = {p.name for p in before.parameters} - {p.name for p in after.parameters}
        more_required = (after.required or 0) > (before.required or 0)
        if not incompatible and not (after.exported and (removed or more_required)):
            continue
        heuristic = kind in _HEURISTIC_PAIRS
        condition = (
            incompatible[0][2]
            if incompatible
            else ("parameter removed" if removed else "required parameter added")
        )
        evidence = [
            _link(
                "native_witness",
                f"head:{caller}->{head_key}:{site.line}",
                facts.project,
                proof=True,
                detail={"condition": cond, "line": site.line},
            )
            for caller, site, cond in incompatible[:8]
        ] + [
            _link(
                "snapshot_fact",
                f"signature:{base_key}->{head_key}",
                before.exact_digest,
                after.exact_digest,
                proof=False,
            )
        ]
        report.drafts.append(
            FindingDraft(
                rule="api.signature_compatibility",
                family="api",
                logical_anchor=f"{after.language}:{after.qualified_name}",
                affected_contract=f"signature:{after.qualified_name}",
                failure_condition=condition,
                root_anchor=f"declaration:{base_key}",
                before=_anchor(before, facts.comparison.base.identifier),
                after=_anchor(after, facts.comparison.head.identifier),
                affected=tuple(
                    Anchor(
                        revision=facts.comparison.head.identifier,
                        path=facts.head_graph.owner(caller) or "",
                        line=site.line or None,
                        declaration=caller if not caller.startswith("file:") else None,
                    )
                    for caller, site, _ in incompatible[:32]
                ),
                triggering="Parameters changed: " + ", ".join(sorted(removed))[:200]
                if removed
                else "Required parameters changed",
                expected="Unchanged call sites remain compatible",
                observed=f"{len(incompatible)} unchanged call site(s) become incompatible"
                if incompatible
                else "Public signature narrowed; external callers are unassessed",
                introduced=_introduced(facts),
                severity="high" if incompatible else "medium",
                proposed_class="demonstrated"
                if incompatible and not heuristic
                else "supported_risk",
                match_confidence=_confidence(kind),
                premises=(
                    _baseline_premise(facts),
                    Premise(
                        name="exact_correspondence",
                        status="unresolved" if heuristic else "satisfied",
                        reason="EDITED_MOVE_HEURISTIC" if heuristic else None,
                    ),
                ),
                evidence=tuple(evidence),
                uncertainty=("EDITED_MOVE_HEURISTIC",) if heuristic else (),
                correction="Keep the previous parameters compatible or update the call sites",
                verification="Call each listed site against the candidate signature",
            )
        )
        if before.returns and after.returns and before.returns != after.returns:
            report.drafts.append(
                FindingDraft(
                    rule="api.signature_compatibility",
                    family="api",
                    logical_anchor=f"{after.language}:{after.qualified_name}",
                    affected_contract=f"returns:{after.qualified_name}",
                    failure_condition="return annotation changed",
                    root_anchor=f"declaration:{base_key}",
                    before=_anchor(before, facts.comparison.base.identifier),
                    after=_anchor(after, facts.comparison.head.identifier),
                    triggering="Return annotation changed",
                    expected="Consumers of the return value stay compatible",
                    observed=f"{before.returns[:120]} -> {after.returns[:120]}",
                    introduced=_introduced(facts),
                    severity="medium",
                    proposed_class="supported_risk",
                    match_confidence=_confidence(kind),
                    premises=(_baseline_premise(facts),),
                    evidence=(
                        _link(
                            "snapshot_fact",
                            f"returns:{base_key}->{head_key}",
                            before.returns,
                            after.returns,
                            proof=False,
                        ),
                    ),
                    uncertainty=("RETURN_CONSUMERS_UNASSESSED",),
                    correction="Confirm every consumer handles the new return shape",
                    verification="Type-check or test the consumers of this declaration",
                )
            )
    report.evaluated["api.signature_compatibility"] = "evaluated"


# ------------------------------------------------------------------ architecture


def _matches(selectors: Iterable[str], path: str) -> bool:
    for selector in selectors:
        if selector.startswith(("module:", "container:", "workspace:")):
            if selector == "module:" + path:
                return True
            continue
        if glob_expression(selector).match(path):
            return True
    return False


def _violations(
    rule_set: RuleSet, edges: Iterable[tuple[str, str]]
) -> dict[tuple[str, str, str], str]:
    found: dict[tuple[str, str, str], str] = {}
    for source, target in edges:
        for item in rule_set.rules:
            if "unconditional" not in item.classes:
                continue
            if item.kind == "forbid":
                if _matches(item.sources, source) and _matches(item.targets, target):
                    found[(item.name, source, target)] = "forbidden dependency"
            else:
                layers = [
                    index for index, layer in enumerate(item.layers) if _matches(layer, source)
                ]
                targets = [
                    index for index, layer in enumerate(item.layers) if _matches(layer, target)
                ]
                if layers and targets and min(targets) < min(layers):
                    found[(item.name, source, target)] = "layer order violated"
    return found


def detect_architecture(
    facts: ReviewFacts, report: DetectorReport, renames: Mapping[str, str]
) -> None:
    rule_set = facts.rule_set
    if rule_set is None or not rule_set.rules:
        report.evaluated["architecture.prohibited_dependency"] = "NO_OWNER_RULE_REVISION"
        return
    reverse = {base: head for head, base in renames.items()}
    base_edges = {
        (reverse.get(source, source), reverse.get(target, target))
        for source, targets in facts.base_graph.imports.items()
        for target in targets
    }
    head_edges = {
        (source, target)
        for source, targets in facts.head_graph.imports.items()
        for target in targets
    }
    before = _violations(rule_set, base_edges)
    after = _violations(rule_set, head_edges)
    emitted = 0
    for (name, source, target), condition in sorted(after.items()):
        if emitted >= facts.limits.architecture_paths:
            report.evaluated["architecture.prohibited_dependency"] = "REVIEW_ARCHITECTURE_CAP"
            break
        emitted += 1
        existed = (name, source, target) in before
        source_covered = source in facts.base or source not in facts.base_paths
        introduced: Introduction = (
            "pre_existing" if existed else "introduced" if facts.baseline else "unknown"
        )
        report.drafts.append(
            FindingDraft(
                rule="architecture.prohibited_dependency",
                family="architecture",
                logical_anchor=f"edge:{source}->{target}",
                affected_contract=f"architecture-rule:{name}",
                failure_condition=condition,
                root_anchor=f"edge:{source}->{target}",
                after=Anchor(revision=facts.comparison.head.identifier, path=source),
                affected=(Anchor(revision=facts.comparison.head.identifier, path=target),),
                triggering=f"{source} imports {target}",
                expected=f"Owner rule '{name}' (revision {rule_set.version}) holds",
                observed="Dependency violates the rule in the candidate",
                introduced=introduced,
                severity="medium",
                proposed_class="demonstrated",
                match_confidence="exact",
                premises=(
                    _baseline_premise(facts),
                    Premise(name="same_rule_revision_both_sides", status="satisfied"),
                    Premise(
                        name="source_covered_both_sides",
                        status="satisfied" if source_covered else "unresolved",
                        reason=None if source_covered else "BASE_SIDE_UNANALYZED",
                    ),
                ),
                evidence=(
                    _link(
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
                uncertainty=("IMPORT_CLASS_APPROXIMATED", "RULE_VIOLATION_NOT_RUNTIME_FAILURE"),
                correction="Remove the dependency or route it through an allowed layer",
                verification="Re-evaluate the same rule revision on both sides",
            )
        )
    report.evaluated.setdefault("architecture.prohibited_dependency", "evaluated")


# ------------------------------------------------------------------ persistence and config


def detect_persistence(
    facts: ReviewFacts, report: DetectorReport, renames: Mapping[str, str]
) -> None:
    for path, head in facts.head.items():
        base = facts.base.get(renames.get(path, path))
        added = set(head.operations) - set(base.operations if base else ())
        added &= {
            "drop_table",
            "drop_column",
            "drop_constraint",
            "rename_table",
            "execute_drop_sql",
        }
        if not added:
            continue
        report.drafts.append(
            FindingDraft(
                rule="persistence.destructive_migration",
                family="persistence",
                logical_anchor=f"file:{path}",
                affected_contract="persistent-schema",
                failure_condition="destructive schema operation added",
                root_anchor=f"file:{path}",
                after=Anchor(revision=facts.comparison.head.identifier, path=path),
                triggering="Added operations: " + ", ".join(sorted(added)),
                expected="Schema changes preserve retained data",
                observed="A destructive schema operation is introduced",
                introduced=_introduced(facts),
                severity="high",
                proposed_class="supported_risk",
                match_confidence="exact",
                premises=(_baseline_premise(facts),),
                evidence=(
                    _link(
                        "snapshot_fact",
                        f"operations:{path}",
                        head.fingerprint,
                        proof=False,
                        detail={"operations": sorted(added)},
                    ),
                ),
                uncertainty=("DATA_LOSS_NOT_ESTABLISHED", "DEPLOYMENT_ORDER_UNASSESSED"),
                correction="Confirm a backup, a populated-data refusal or an expand-contract step",
                verification="Run the migration round trip against populated disposable data",
            )
        )
    report.evaluated["persistence.destructive_migration"] = "evaluated"

    for base_key, head_key in facts.matches.head_for_base.items():
        before, after = facts.base_decls[base_key], facts.head_decls[head_key]
        if before.role != "value" or before.value == after.value:
            continue
        parent = (after.parent or "").lower()
        config = before.kind == "constant" or any(
            token in parent or token in after.path.lower() for token in _CONFIG_PARENTS
        )
        if not config:
            continue
        readers = len(facts.head_graph.callers.get(head_key, set()))
        report.drafts.append(
            FindingDraft(
                rule="configuration.default_changed",
                family="configuration",
                logical_anchor=f"{after.language}:{after.qualified_name}",
                affected_contract=f"default:{after.qualified_name}",
                failure_condition="configuration default changed",
                root_anchor=f"declaration:{base_key}",
                before=_anchor(before, facts.comparison.base.identifier),
                after=_anchor(after, facts.comparison.head.identifier),
                triggering="Default value changed",
                expected="Deployments relying on the previous default are unaffected",
                observed=f"{(before.value or 'unset')[:120]} -> {(after.value or 'unset')[:120]}",
                introduced=_introduced(facts),
                severity="medium",
                proposed_class="supported_risk",
                match_confidence=_confidence(facts.kind(base_key)),
                premises=(_baseline_premise(facts),),
                evidence=(
                    _link(
                        "snapshot_fact",
                        f"default:{base_key}->{head_key}",
                        before.exact_digest,
                        after.exact_digest,
                        proof=False,
                        detail={"resolved_readers": readers},
                    ),
                ),
                uncertainty=("DOWNSTREAM_READERS_UNASSESSED",),
                correction="Document the new default or keep the previous one",
                verification="Check every reader of this setting under the new default",
            )
        )
    report.evaluated["configuration.default_changed"] = "evaluated"


# ------------------------------------------------------------------ security and behavior


def _guard_elsewhere(facts: ReviewFacts, head_key: str, guards: set[str]) -> list[str]:
    """Counterevidence: a removed guard condition still enforced by a caller or callee."""
    found: list[str] = []
    neighbours = set(facts.head_graph.callers.get(head_key, set()))
    item = facts.head_decls.get(head_key)
    if item is not None:
        for callee, callers in facts.head_graph.callers.items():
            if head_key in callers:
                neighbours.add(callee)
    for node in sorted(neighbours):
        other = facts.head_decls.get(node)
        if other is not None and guards & set(other.guards):
            found.append(node)
    return found


def detect_security_behavior(facts: ReviewFacts, report: DetectorReport) -> None:
    for base_key, head_key in facts.matches.head_for_base.items():
        kind = facts.kind(base_key)
        if kind in _STABLE:
            continue
        before, after = facts.base_decls[base_key], facts.head_decls[head_key]
        if before.role != "callable":
            continue
        confidence = _confidence(kind)
        heuristic = confidence != "exact"
        removed_guards = set(before.guards) - set(after.guards)
        removed_decorators = set(before.decorators) - set(after.decorators)
        if removed_guards or removed_decorators:
            elsewhere = _guard_elsewhere(facts, head_key, removed_guards)
            exposure = len(facts.head_graph.callers.get(head_key, set()))
            severity: Severity = "high" if (after.exported or exposure) else "medium"
            report.drafts.append(
                FindingDraft(
                    rule="security.guard_removed",
                    family="security",
                    logical_anchor=f"{after.language}:{after.qualified_name}",
                    affected_contract=f"guard:{after.qualified_name}",
                    failure_condition="guard removed" if removed_guards else "decorator removed",
                    root_anchor=f"declaration:{base_key}",
                    before=_anchor(before, facts.comparison.base.identifier),
                    after=_anchor(after, facts.comparison.head.identifier),
                    triggering=f"{len(removed_guards)} guard condition(s) and "
                    f"{len(removed_decorators)} decorator(s) removed",
                    expected="Inputs reaching this declaration stay checked",
                    observed="The local check is absent in the candidate",
                    introduced=_introduced(facts),
                    severity=severity,
                    proposed_class="supported_risk",
                    match_confidence=confidence,
                    premises=(
                        _baseline_premise(facts),
                        Premise(
                            name="not_enforced_elsewhere",
                            status="contradicted" if elsewhere else "unresolved",
                            reason="GUARD_FOUND_NEARBY" if elsewhere else "ENFORCEMENT_UNSEARCHED",
                        ),
                    ),
                    contrary=tuple(
                        _link("counterevidence", f"head:guard:{node}", facts.project, proof=True)
                        for node in elsewhere[:8]
                    ),
                    evidence=(
                        _link(
                            "snapshot_fact",
                            f"guards:{base_key}->{head_key}",
                            before.exact_digest,
                            after.exact_digest,
                            proof=False,
                            detail={"decorators": sorted(removed_decorators)[:16]},
                        ),
                    ),
                    uncertainty=("CHECK_MAY_BE_ENFORCED_ELSEWHERE",)
                    + (("EDITED_MOVE_HEURISTIC",) if heuristic else ()),
                    correction="Restore the check or show where it is enforced",
                    verification="Exercise the declaration with invalid input on both sides",
                )
            )
        removed_raises = set(before.raises) - set(after.raises)
        added_raises = set(after.raises) - set(before.raises)
        if removed_raises or added_raises:
            report.drafts.append(
                FindingDraft(
                    rule="behavior.error_path_changed",
                    family="behavior",
                    logical_anchor=f"{after.language}:{after.qualified_name}",
                    affected_contract=f"errors:{after.qualified_name}",
                    failure_condition="raised error types changed",
                    root_anchor=f"declaration:{base_key}",
                    before=_anchor(before, facts.comparison.base.identifier),
                    after=_anchor(after, facts.comparison.head.identifier),
                    triggering="Raised types: -"
                    + ",".join(sorted(removed_raises))[:150]
                    + " +"
                    + ",".join(sorted(added_raises))[:150],
                    expected="Callers handle every raised type",
                    observed="The error path differs from the baseline",
                    introduced=_introduced(facts),
                    severity="medium",
                    proposed_class="supported_risk",
                    match_confidence=confidence,
                    premises=(_baseline_premise(facts),),
                    evidence=(
                        _link(
                            "snapshot_fact",
                            f"raises:{base_key}->{head_key}",
                            before.exact_digest,
                            after.exact_digest,
                            proof=False,
                        ),
                    ),
                    uncertainty=("HANDLERS_UNASSESSED",),
                    correction="Confirm callers handle the new error path",
                    verification="Test the failing input against each caller",
                )
            )
        before_literals, after_literals = Counter(before.literals), Counter(after.literals)
        dropped = list((before_literals - after_literals).elements())
        gained = list((after_literals - before_literals).elements())
        if dropped and gained and len(dropped) <= 4 and len(gained) <= 4:
            report.drafts.append(
                FindingDraft(
                    rule="behavior.constant_changed",
                    family="behavior",
                    logical_anchor=f"{after.language}:{after.qualified_name}",
                    affected_contract=f"constants:{after.qualified_name}",
                    failure_condition="literal value changed",
                    root_anchor=f"declaration:{base_key}",
                    before=_anchor(before, facts.comparison.base.identifier),
                    after=_anchor(after, facts.comparison.head.identifier),
                    triggering="Literal values changed",
                    expected="Behavior bound to the previous constants is intended to change",
                    observed=(", ".join(dropped)[:180] + " -> " + ", ".join(gained)[:180]),
                    introduced=_introduced(facts),
                    severity="low",
                    proposed_class="supported_risk",
                    match_confidence=confidence,
                    premises=(_baseline_premise(facts),),
                    evidence=(
                        _link(
                            "snapshot_fact",
                            f"literals:{base_key}->{head_key}",
                            before.exact_digest,
                            after.exact_digest,
                            proof=False,
                        ),
                    ),
                    uncertainty=("BEHAVIORAL_EFFECT_UNPROVEN",),
                    correction="Confirm the new constant is intended",
                    verification="Test behavior that depends on the changed value",
                )
            )
    report.evaluated["security.guard_removed"] = "evaluated"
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
                    _baseline_premise(facts),
                    Premise(
                        name="comparable_conditions",
                        status="satisfied" if comparable else "unresolved",
                        reason=None if comparable else "ENVIRONMENT_NOT_COMPARABLE",
                    ),
                ),
                evidence=(
                    _link(
                        "paired_check" if check.baseline != "unavailable" else "observed_failure",
                        check.receipt,
                        check.environment,
                        proof=check.baseline != "unavailable",
                    ),
                ),
                uncertainty=() if comparable else ("OBSERVED_FAILURE_DOES_NOT_PROVE_INTRODUCTION",),
                correction="Fix the regression or update the requirement explicitly",
                verification="Repeat the paired check under the same environment",
            )
        )
    report.evaluated["tests.paired_regression"] = "evaluated"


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
            _link(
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


def run_detectors(facts: ReviewFacts, renames: Mapping[str, str]) -> DetectorReport:
    report = DetectorReport()
    detect_api(facts, report)
    detect_architecture(facts, report, renames)
    detect_persistence(facts, report, renames)
    detect_security_behavior(facts, report)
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
        if roots >= 1 and not unresolved and draft.match_confidence == "exact":
            return "demonstrated", roots, tuple(uncertainty), None
        reasons = ["PREMISE_UNRESOLVED:" + p.name for p in unresolved]
        if draft.match_confidence != "exact":
            reasons.append("EDITED_MOVE_NEVER_SOLE_PROOF")
        if roots < 1:
            reasons.append("NO_NATIVE_WITNESS")
        return "supported_risk", roots, tuple(uncertainty + reasons), None
    return draft.proposed_class, roots, tuple(uncertainty), None


# ------------------------------------------------------------------ model pass


def screened_context(facts: ReviewFacts, drafts: Sequence[FindingDraft]) -> ScreenedContext:
    """Contracts and minimal paths only: no source text, no secrets, no remote prose."""
    changed = [
        key for key in (*facts.base_decls, *facts.head_decls) if facts.kind(key) not in _STABLE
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
        anchor = item.get("anchor")
        if not (
            isinstance(references, list)
            and references
            and len(references) <= 16
            and all(isinstance(ref, str) for ref in references)
            and all(
                isinstance(text, str) and 1 <= len(text) <= 400
                for text in (mechanism, check, remedy)
            )
            and isinstance(anchor, str)
        ):
            rejected.append({"index": index, "reason": "HYPOTHESIS_MALFORMED"})
            continue
        cited = [*references, anchor]
        if any(ref not in context.references for ref in cited):
            rejected.append({"index": index, "reason": "FALSE_CITATION"})
            continue
        target = facts.head_decls.get(anchor) or facts.base_decls.get(anchor)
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
                after=_anchor(target, facts.comparison.head.identifier),
                triggering="Model hypothesis (validated citations)",
                expected=str(check)[:400],
                observed=str(mechanism)[:400],
                introduced="unknown",
                severity="low",
                proposed_class="supported_risk",
                match_confidence="none",
                evidence=(
                    _link("model_hypothesis", f"hypothesis:{index}", mechanism, proof=False),
                    *(
                        _link("snapshot_fact", f"reacquired:{ref}", ref, proof=False)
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
