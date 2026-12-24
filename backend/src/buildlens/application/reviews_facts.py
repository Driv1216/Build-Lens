"""The facts every review detector reads, and the small builders they share."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from buildlens.application.reviews_impact import SideGraph, Traversal
from buildlens.application.reviews_matcher import MatchResult
from buildlens.application.reviews_ports import DecisionNote, PairedCheck
from buildlens.domain.architecture_rules import RuleSet
from buildlens.domain.reviews import (
    Anchor,
    Declaration,
    EvidenceLink,
    FileFacts,
    FindingDraft,
    FrozenComparison,
    Introduction,
    MatchConfidence,
    Premise,
    ReviewLimits,
    lineage,
)
from buildlens.domain.tools import Json

EXACT_PAIRS = frozenset({"stable_identity", "exact_subtree_move"})
HEURISTIC_PAIRS = frozenset({"edited_move"})
STABLE = frozenset({"unchanged", "exact_move"})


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
    renames: Mapping[str, str] = field(default_factory=dict)
    """Head path -> baseline path of a unique exact file move."""
    callers_searched: bool = False
    """Every source file of the candidate was searched for the changed names, and each file that
    mentions one was analyzed."""
    unread_sources: frozenset[str] = frozenset()
    """Changed or context source files that no parser could read."""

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

    def base_path(self, path: str) -> str:
        return self.renames.get(path, path)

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
        return self.kind(key) in STABLE


@dataclass
class DetectorReport:
    drafts: list[FindingDraft] = field(default_factory=list)
    evaluated: dict[str, str] = field(default_factory=dict)
    """rule ID -> ``evaluated`` or a bounded reason it could not be evaluated."""


def anchor(item: Declaration | None, revision: str | None) -> Anchor | None:
    if item is None:
        return None
    return Anchor(
        revision=revision,
        path=item.path,
        line=item.line,
        end_line=item.end_line,
        declaration=item.key,
    )


def logical(item: Declaration) -> str:
    """The cause anchor. It names the module, so equal names in two files are two causes."""
    return f"{item.language}:{item.path}:{item.qualified_name}"[:600]


def link(
    kind: str, reference: str, *parts: object, proof: bool, detail: Json | None = None
) -> EvidenceLink:
    return EvidenceLink(
        kind=kind,
        reference=reference[:300],
        lineage=lineage(kind, reference, *parts),
        proof_eligible=proof,
        detail=detail or {},
    )


def introduced(facts: ReviewFacts) -> Introduction:
    return "introduced" if facts.baseline else "unknown"


def baseline_premise(facts: ReviewFacts) -> Premise:
    return Premise(
        name="baseline_available",
        status="satisfied" if facts.baseline else "unresolved",
        reason=None if facts.baseline else "BASELINE_MISSING_OR_UNCONFIRMED",
    )


def confidence(kind: str) -> MatchConfidence:
    if kind in EXACT_PAIRS or kind in STABLE:
        return "exact"
    return "heuristic" if kind in HEURISTIC_PAIRS else "none"
