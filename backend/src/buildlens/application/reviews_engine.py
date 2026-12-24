"""The review pipeline as one pure function (stable entry point).

``ReviewService`` and the evaluation harness both call this module, so a fixture is judged by
exactly the code a real review runs. Nothing here reads a file, a database or a clock.

    result = analyze(EngineInput(project=..., comparison=..., rows=..., base=..., head=...))
    verdict = settle(result, project_id, review_id, at, body=policy_body)

``analyze`` matches declarations, builds both graphs, measures impact and runs the detectors.
``settle`` turns the drafts into findings, coverage and a recommendation. ``result.report.drafts``
may be extended in between (the optional model pass does).

Supply ``base_paths`` and ``head_paths`` (every file of each tree) whenever they are known. Without
them the import resolver knows only the analysed files, and a missing name can then not be proven.
Facts recorded by ``review-parser.v1`` are accepted; they list no module surface, so they support
weaker conclusions, never wrong ones.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from buildlens.application.module_resolution import ModuleConfigs, ModuleResolver
from buildlens.application.reviews_context import Changes, changes
from buildlens.application.reviews_detectors import run_detectors
from buildlens.application.reviews_facts import DetectorReport, ReviewFacts
from buildlens.application.reviews_impact import (
    affected_tests,
    build_graph,
    possible_callers,
    summarize,
    traverse,
)
from buildlens.application.reviews_matcher import MatchResult, match
from buildlens.application.reviews_policy import build_findings, evaluate
from buildlens.application.reviews_ports import DecisionNote, PairedCheck
from buildlens.domain.architecture_rules import RuleSet
from buildlens.domain.reviews import (
    DEFAULT_LIMITS,
    Coverage,
    Enforcement,
    ExecutionCoverage,
    FileFacts,
    Finding,
    FrozenComparison,
    ImpactSummary,
    MatcherMode,
    PathRow,
    Recommendation,
    ReviewException,
    ReviewLimits,
    ReviewPolicy,
    ReviewPolicyBody,
)

# Prose and images cannot change what the program does. Every other changed file that no parser
# read is reported as unassessed.
_PROSE = (".md", ".mdx", ".rst", ".txt", ".adoc", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico")
_PROSE_NAMES = frozenset(
    "license licence notice copying authors contributors changelog readme codeowners .gitignore "
    ".gitattributes .editorconfig".split()
)


@dataclass(frozen=True)
class EngineInput:
    project: str
    comparison: FrozenComparison
    rows: Sequence[PathRow]
    base: Mapping[str, FileFacts]
    head: Mapping[str, FileFacts]
    renames: Mapping[str, str] = field(default_factory=dict)
    """Added head path -> removed baseline path for unique exact file moves."""
    mode: MatcherMode = "exact"
    limits: ReviewLimits = DEFAULT_LIMITS
    rule_set: RuleSet | None = None
    paired: Sequence[PairedCheck] = ()
    notes: Sequence[DecisionNote] = ()
    base_paths: frozenset[str] = frozenset()
    head_paths: frozenset[str] = frozenset()
    """Derived from ``base_paths`` and the rows when it is empty."""
    base_configs: ModuleConfigs = ModuleConfigs()
    head_configs: ModuleConfigs = ModuleConfigs()
    analyzed: Sequence[str] | None = None
    """Changed paths read completely on both sides. Derived from the facts when ``None``."""
    whole: bool = True
    """This slice covers every eligible changed path."""
    callers_searched: bool = False
    """All candidate sources were searched for what changed, and every mention was analyzed."""
    unread: Sequence[str] = ()
    """Possible uses of a changed contract that no parser could look at."""
    caps: frozenset[str] = frozenset()


@dataclass
class EngineResult:
    given: EngineInput
    facts: ReviewFacts
    matches: MatchResult
    changes: Changes
    impact: ImpactSummary
    report: DetectorReport
    analyzed: list[str]
    caps: set[str]
    nodes: int = 0
    edges: int = 0
    wanted: set[str] = field(default_factory=set)
    """Files that would settle an open question about a changed name, if they were read."""


@dataclass(frozen=True)
class Verdict:
    findings: list[Finding]
    coverage: Coverage
    recommendation: Recommendation


def _head_paths(given: EngineInput) -> frozenset[str]:
    if given.head_paths or not given.base_paths:
        return given.head_paths
    gone = {row.previous_path or row.path for row in given.rows if row.change != "added"}
    kept = {row.path for row in given.rows if row.change != "removed"}
    return (given.base_paths - gone) | kept


def _analyzed(given: EngineInput) -> list[str]:
    if given.analyzed is not None:
        return list(given.analyzed)
    ready = {"parsed"}
    return [
        row.path
        for row in given.rows
        if row.eligibility == "eligible"
        and (
            row.change == "removed"
            or (row.path in given.head and given.head[row.path].status in ready)
        )
        and (
            row.change == "added"
            or (
                (row.previous_path or row.path) in given.base
                and given.base[row.previous_path or row.path].status in ready
            )
        )
    ]


def _wanted(facts: ReviewFacts, change: Changes) -> set[str]:
    names = set(change.names)
    for item in facts.head_decls.values():
        if item.type_facts is not None:
            names |= {base.rsplit(".", 1)[-1] for base in item.type_facts.bases}
    return {path for path, asked in facts.head_graph.binder.wanted.items() if asked & names} - set(
        facts.head
    )


def analyze(given: EngineInput) -> EngineResult:
    limits = given.limits
    matches = match(
        given.base,
        given.head,
        mode=given.mode,
        renames=given.renames,
        candidate_limit=limits.candidates,
        comparison_limit=limits.comparisons,
    )
    caps = set(given.caps)
    if matches.capped:
        caps.add("REVIEW_COMPARISON_CAP")
    change = changes(given.base, given.head, matches, given.renames)
    producer = given.comparison.producers.get("parser", "review-parser")
    head_paths = _head_paths(given)
    listed = given.comparison.manifest == "complete" and bool(given.base_paths)
    base_graph = build_graph(
        "base",
        given.base,
        producer,
        ModuleResolver(given.base_paths | set(given.base), given.base_configs),
        complete=listed,
    )
    head_graph = build_graph(
        "head",
        given.head,
        producer,
        ModuleResolver(head_paths | set(given.head), given.head_configs),
        complete=listed,
    )
    changed_head = frozenset(row.path for row in given.rows if row.change != "removed")
    changed_base = {(row.previous_path or row.path) for row in given.rows if row.change != "added"}
    stable = {key for key, kind in matches.kinds.items() if kind in {"unchanged", "exact_move"}}
    before = traverse(
        base_graph,
        change.seeds,
        stable | {path for path in given.base if path not in changed_base},
        limits,
        change.contracts,
    )
    after = traverse(
        head_graph,
        change.seeds,
        stable | {path for path in given.head if path not in changed_head},
        limits,
        change.contracts,
    )
    # A removed method has no node in the candidate; calls that may still mean it are found there.
    removed = [
        base_graph.declarations[key] for key in change.contracts if key in base_graph.declarations
    ]
    after.frontier |= possible_callers(head_graph, removed)
    if change.broken and any(
        not cfg.readable for cfg in (*given.base_configs.items, *given.head_configs.items)
    ):
        after.frontier.add("head:module_configuration_unavailable")
    if change.broken and not given.callers_searched:
        after.frontier.add("head:caller_search_incomplete")
    for path, file in given.head.items():
        if file.module_facts and any(
            value.replace(":", ".").split(".")[-1] in change.names
            for value in file.module_facts.strings
        ):
            after.frontier.add(f"head:dynamic_reference:{path}"[:300])
    for (target, caller), sites in head_graph.sites.items():
        if target in change.contracts and any(site.star for site in sites):
            after.frontier.add(f"head:unpacked_arguments:{head_graph.owner(caller)}"[:300])
    for reference in head_graph.references:
        if reference.binding.status == "unknown" and reference.name.split(".")[-1] in change.names:
            after.frontier.add(f"head:unresolved_binding:{reference.path}"[:300])
    caps |= before.caps | after.caps
    analyzed = _analyzed(given)
    eligible = sum(1 for row in given.rows if row.eligibility == "eligible")
    impact = summarize(
        before,
        after,
        affected_tests(head_graph, set(changed_head & set(given.head)), change.seeds),
        given.whole and not caps and len(analyzed) == eligible,
        given.unread,
    )
    facts = ReviewFacts(
        project=given.project,
        comparison=given.comparison,
        base=given.base,
        head=given.head,
        matches=matches,
        base_graph=base_graph,
        head_graph=head_graph,
        base_traversal=before,
        head_traversal=after,
        rule_set=given.rule_set,
        paired=given.paired,
        notes=given.notes,
        limits=limits,
        changed_paths=changed_head,
        base_paths=given.base_paths,
        renames=given.renames,
        callers_searched=given.callers_searched and not given.unread and not after.frontier,
        unread_sources=frozenset(
            row.path
            for row in given.rows
            if row.eligibility != "eligible" and row.change != "removed"
        ),
    )
    return EngineResult(
        given=given,
        facts=facts,
        matches=matches,
        changes=change,
        impact=impact,
        report=run_detectors(facts),
        analyzed=analyzed,
        caps=caps,
        nodes=before.nodes + after.nodes,
        edges=before.edges + after.edges,
        wanted=_wanted(facts, change),
    )


def unassessed(rows: Iterable[PathRow]) -> list[str]:
    """Changed files that may affect behavior and that no detector read."""
    found: list[str] = []
    for row in rows:
        if row.eligibility == "eligible":
            continue
        name = row.path.rsplit("/", 1)[-1].lower()
        if name.endswith(_PROSE) and not name.startswith(("requirements", "constraints")):
            continue
        if name.split(".")[0] in _PROSE_NAMES or name in _PROSE_NAMES:
            continue
        found.append(row.path)
    return found


def coverage_of(
    result: EngineResult,
    *,
    observed_total: int | None = None,
    unknown_paths: bool = False,
    slice_offset: int = 0,
    continuation: str | None = None,
) -> Coverage:
    given = result.given
    comparison = given.comparison
    eligible = sum(1 for row in given.rows if row.eligibility == "eligible")
    ratio = (
        min(1.0, len(result.analyzed) / eligible)
        if eligible
        else (0.0 if comparison.metadata_only else 1.0)
    )
    comparable = [
        item.comparable and item.baseline != "unavailable" and item.candidate != "unavailable"
        for item in given.paired
    ]
    execution: ExecutionCoverage = (
        "none" if not comparable else "observed" if all(comparable) else "partial"
    )
    return Coverage(
        manifest=comparison.manifest,
        listed_paths=len(given.rows),
        observed_total=observed_total,
        unknown_paths=unknown_paths or comparison.manifest != "complete",
        eligible=eligible,
        analyzed=len(result.analyzed),
        semantic_ratio=round(ratio, 6),
        impact=result.impact.coverage,
        impact_frontier=len(result.impact.frontier),
        execution=execution,
        slice_offset=slice_offset,
        continuation=continuation,
        caps_reached=tuple(sorted(result.caps)),
        unassessed_paths=len(unassessed(given.rows)),
    )


def has_paired_evidence(checks: Iterable[PairedCheck]) -> bool:
    """A failure seen only on the candidate is evidence, but it is not a pair."""
    return any(
        item.comparable and item.baseline != "unavailable" and item.candidate != "unavailable"
        for item in checks
    )


def settle(
    result: EngineResult,
    project: UUID,
    review: UUID,
    at: datetime,
    *,
    policy: ReviewPolicy | None = None,
    exceptions: Iterable[ReviewException] = (),
    body: ReviewPolicyBody | None = None,
    enforcement: Enforcement = "enforced",
) -> Verdict:
    """Findings, coverage and the policy outcome without review history."""
    findings = build_findings(project, review, result.report.drafts, at)
    coverage = coverage_of(result)
    recommendation = evaluate(
        findings,
        coverage,
        result.given.comparison,
        result.report.evaluated,
        policy,
        exceptions,
        at,
        body=body,
        paired_evidence=has_paired_evidence(result.given.paired),
        enforcement=enforcement,
    )
    return Verdict(findings, coverage, recommendation)
