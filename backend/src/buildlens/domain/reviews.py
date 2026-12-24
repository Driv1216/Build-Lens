"""Milestone G Stage 37: semantic review and project enforcement.

Immutable, provider-independent contracts. No FastAPI, SDK, SQLAlchemy or LangGraph types
appear here. A review answers three questions about one frozen comparison: what changed in the
project's contracts or behavior, who could be affected, and what evidence would justify acting
on it. Every answer carries its revision, scope and limits.

Separation of epistemic classes:

* Review evidence classes (:data:`EvidenceClass`) are their own classification. They never
  reuse or modify ``domain/knowledge.py`` or ``claims.v1``: a ``verified`` claim there means a
  satisfied check, whereas a ``demonstrated`` review finding carries its own failure witness.
* Provider file lists and hunks are remote observations. They guide selection only and never
  become authoritative local snapshot identities.
* Matcher scores are ranking heuristics, never probabilities or proof of equivalence.
* Model text is never proof. A model hypothesis is accepted only after native code reacquires
  every cited fact, and it can never set proof, severity policy, access or publication.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import Field, JsonValue, field_validator, model_validator

from buildlens.domain.external import (
    OPERATOR_TRUST,
    Contract,
    ExternalError,
    Json,
    digest,
)

REVIEWS_VERSION: Final = "reviews.v1"
POLICY_SCHEMA: Final = "review-policy.v1"
POLICY_EVALUATION_VERSION: Final = "review-policy-eval.v2"
EXCEPTION_SCHEMA: Final = "review-exception.v1"
PARSER_VERSION: Final = "review-parser.v2"
MATCHER_VERSION: Final = "review-matcher.v2"
IMPACT_VERSION: Final = "review-impact.v2"
DETECTORS_VERSION: Final = "review-detectors.v2"
CAUSE_V1: Final = "review-cause.v1"
CAUSE_VERSION: Final = "review-cause.v2"
PUBLICATION_VERSION: Final = "review-publication.v1"

GITHUB_FILE_CAP: Final = 3000
"""GitHub's pull request file endpoint lists at most 3,000 files."""
GITHUB_PAGE_SIZE: Final = 100
MAX_PATCH_REVIEW_FILES: Final = 8
"""The Stage 16 patch authority (``domain/impact_patch.py``) is reused unchanged."""

# Calibration starting point (Stage 37 plan, section 2). Frozen before any holdout.
WEIGHT_STRUCTURE: Final = 0.40
WEIGHT_SIGNATURE: Final = 0.25
WEIGHT_NEIGHBORHOOD: Final = 0.25
WEIGHT_CONTEXT: Final = 0.10
MATCH_THRESHOLD: Final = 0.80
MATCH_MARGIN: Final = 0.15
MATCH_MIN_SIGNALS: Final = 2
SIGNAL_SUPPORT: Final = 0.5
"""A present signal supports a candidate only at or above this value."""
MIN_MOVE_SIZE: Final = 16
"""Fewest syntax nodes for a subtree to identify a declaration whose name also changed. Smaller
bodies (``return True``) are shared by unrelated declarations."""
MIN_IDENTIFIER_OVERLAP: Final = 0.85
"""Edited moves need this identifier overlap unless the declared name is unchanged. It separates a
moved function from a sibling that has the same shape over a different entity."""

_SHA64 = r"^[0-9a-f]{64}$"
_SHA40 = r"^[0-9a-f]{40}$"
_RULE = r"^[a-z]+\.[a-z][a-z0-9_]{1,62}$"
_GLOB = re.compile(r"^[A-Za-z0-9_.@/*?-]{1,512}$")
_SERIES = r"^[a-z0-9][a-z0-9:._/-]{0,199}$"

Sha64 = Annotated[str, Field(pattern=_SHA64)]
Sha40 = Annotated[str, Field(pattern=_SHA40)]
RuleId = Annotated[str, Field(pattern=_RULE)]

OriginKind = Literal["snapshots", "build", "patch", "github_pr"]
SideAuthority = Literal[
    "snapshot", "build_checkpoint", "patch_overlay", "remote_observation", "missing"
]
ChangeKind = Literal["added", "removed", "modified", "renamed"]
PathStatus = Literal[
    "added", "removed", "modified", "renamed", "binary", "generated", "excluded", "unavailable"
]
Eligibility = Literal["eligible", "ineligible", "unknown"]
ParseStatus = Literal["parsed", "partial", "failed", "unsupported", "not_attempted"]
ProofCoverage = Literal["analyzed", "partial", "listed_only", "unassessed", "not_applicable"]
ManifestCompleteness = Literal["complete", "truncated", "partial", "metadata_only"]
ImpactCoverage = Literal["complete", "partial", "none"]
ExecutionCoverage = Literal["observed", "partial", "none"]
MatcherMode = Literal["exact", "calibrated"]
MatchKind = Literal[
    "unchanged",
    "exact_move",
    "stable_identity",
    "exact_subtree_move",
    "edited_move",
    "ambiguous",
    "split",
    "merged",
    "copied",
    "added",
    "removed",
]
MatchConfidence = Literal["exact", "heuristic", "none"]
EvidenceClass = Literal[
    "demonstrated", "supported_risk", "unresolved_or_conflicting", "unsupported"
]
PUBLISHABLE_CLASSES: Final[frozenset[str]] = frozenset(
    {"demonstrated", "supported_risk", "unresolved_or_conflicting"}
)
Severity = Literal["critical", "high", "medium", "low"]
SEVERITY_ORDER: Final[dict[str, int]] = {"low": 0, "medium": 1, "high": 2, "critical": 3}
Introduction = Literal["introduced", "pre_existing", "unknown"]
HistoryState = Literal["open", "recurring", "resolved", "unassessed"]
RunState = Literal["completed", "partial", "metadata_only", "failed"]
RuleFamily = Literal[
    "api",
    "architecture",
    "persistence",
    "configuration",
    "security",
    "behavior",
    "history",
    "tests",
    "model",
]
EvidenceKind = Literal[
    "native_witness",
    "paired_check",
    "observed_failure",
    "snapshot_fact",
    "remote_observation",
    "model_hypothesis",
    "memory_note",
    "counterevidence",
]
PolicyState = Literal["proposed", "active", "superseded"]
ExceptionState = Literal["proposed", "active", "expired", "revoked"]
ReviewEvent = Literal["COMMENT", "APPROVE", "REQUEST_CHANGES"]
Enforcement = Literal["advisory", "enforced"]
"""``advisory`` never blocks: a finding that the policy would block is listed in
``Recommendation.would_block``. It is the shipped mode until review precision is demonstrated."""
PublicationState = Literal[
    "previewed",
    "published",
    "published_stale",
    "delivery_unknown",
    "invalidated",
    "failed",
]
Outcome = Literal["request_changes", "comment", "incomplete", "no_blocking_findings"]
Disposition = Literal["blocking", "advisory", "existing_debt", "excepted", "omitted"]
ReviewErrorKind = Literal[
    "invalid",
    "not_found",
    "revision_conflict",
    "stale_authority",
    "unsupported_contract",
    "exhausted_budget",
    "denial",
    "disabled",
    "unavailable",
    "duplicate_intent",
    "terminal_auth_required",
    "audit_unavailable",
    "delivery_unknown",
]


def review_error(kind: ReviewErrorKind, code: str) -> ExternalError:
    """Stage 37 reuses the Stage 35 typed error (stable code, HTTP-mapped kind)."""
    return ExternalError(kind, code)


def review_digest(value: object, *, domain: str = REVIEWS_VERSION) -> str:
    result: str = digest(value, domain=domain)
    return result


def safe_glob(value: str) -> str:
    if not _GLOB.match(value) or ".." in value.split("/") or value.startswith("/"):
        raise ValueError("Scope selectors are restricted relative globs (*, ** and ?)")
    return value


Glob = Annotated[str, Field(min_length=1, max_length=512)]


# ------------------------------------------------------------------ bounded work


class ReviewLimits(Contract):
    """Proposed starting limits per review slice (Stage 37 plan, section 3). Tighter producer
    limits always apply; reaching a cap stops with explicit partial coverage."""

    source_files: int = Field(default=64, ge=1, le=64)
    architecture_paths: int = Field(default=16, ge=1, le=16)
    candidates: int = Field(default=20, ge=1, le=20)
    hops: int = Field(default=3, ge=1, le=3)
    nodes: int = Field(default=256, ge=1, le=256)
    edges: int = Field(default=1024, ge=1, le=1024)
    file_bytes: int = Field(default=1024 * 1024, ge=1, le=1024 * 1024)
    evidence_bytes: int = Field(default=8 * 1024 * 1024, ge=1, le=8 * 1024 * 1024)
    comparisons: int = Field(default=20_000, ge=1, le=20_000)
    manifest_rows: int = Field(default=GITHUB_FILE_CAP, ge=1, le=GITHUB_FILE_CAP)
    context_files: int = Field(default=96, ge=0, le=256, exclude_if=lambda v: v == 96)
    """Unchanged files parsed because they mention a changed declaration."""
    scan_files: int = Field(default=5000, ge=0, le=20_000, exclude_if=lambda v: v == 5000)
    scan_bytes: int = Field(
        default=64 * 1024 * 1024,
        ge=0,
        le=256 * 1024 * 1024,
        exclude_if=lambda v: v == 64 * 1024 * 1024,
    )
    """Source read once to find those mentions; it is not parsed or stored."""


DEFAULT_LIMITS: Final = ReviewLimits()


class ReviewUsage(Contract):
    files_parsed: int = 0
    bytes_read: int = 0
    comparisons: int = 0
    graph_nodes: int = 0
    graph_edges: int = 0
    evidence_bytes: int = 0
    context_files: int = Field(default=0, exclude_if=lambda v: not v)
    scanned_files: int = Field(default=0, exclude_if=lambda v: not v)
    scanned_bytes: int = Field(default=0, exclude_if=lambda v: not v)


# ------------------------------------------------------------------ comparison origins


class SnapshotPairOrigin(Contract):
    kind: Literal["snapshots"] = "snapshots"
    base: UUID
    head: UUID

    @model_validator(mode="after")
    def _distinct(self) -> SnapshotPairOrigin:
        if self.base == self.head:
            raise ValueError("A comparison needs two distinct snapshots")
        return self


class BuildOrigin(Contract):
    """A sealed Build baseline and one retained checkpoint of the same run."""

    kind: Literal["build"] = "build"
    run: UUID
    checkpoint: Sha64


class PatchOrigin(Contract):
    """An exact Stage 16 patch over an admitted snapshot. Parsed by the unchanged Stage 16
    authority (eight files, 256 KiB, same-path hunks). Larger or structural changes need a
    pair of inventories or a pinned PR comparison."""

    kind: Literal["patch"] = "patch"
    base: UUID
    patch: str = Field(min_length=1, max_length=256 * 1024)


class PullRequestOrigin(Contract):
    """A GitHub pull request observed through completed Stage 35 reads.

    ``pull_request`` is a succeeded ``github.pull_request`` attempt and ``files`` are the
    succeeded ``github.pull_request_files`` pages in order. Optional local snapshots are the
    only way a side becomes authoritative: each must record the matching commit, clean."""

    kind: Literal["github_pr"] = "github_pr"
    connection: UUID
    pull_number: int = Field(ge=1, le=10**9)
    pull_request: UUID
    files: tuple[UUID, ...] = Field(min_length=1, max_length=GITHUB_FILE_CAP // GITHUB_PAGE_SIZE)
    base_snapshot: UUID | None = None
    head_snapshot: UUID | None = None


ComparisonOrigin = Annotated[
    SnapshotPairOrigin | BuildOrigin | PatchOrigin | PullRequestOrigin,
    Field(discriminator="kind"),
]


class SideRef(Contract):
    """One side of a frozen comparison and the authority that established it."""

    authority: SideAuthority
    identifier: str | None = Field(default=None, max_length=200)
    tree_digest: Sha64 | None = None
    commit: Sha40 | None = None
    files: int = Field(default=0, ge=0)
    gaps: tuple[str, ...] = ()

    @property
    def available(self) -> bool:
        return self.authority in {"snapshot", "build_checkpoint", "patch_overlay"}


class PullRequestBinding(Contract):
    """What a pull request comparison is bound to. Fork contents are untrusted: they are never
    checked out or executed, and only selected exact blobs are compared."""

    connection: UUID
    repository: str = Field(max_length=200)
    repository_id: str | None = None
    head_repository: str | None = None
    head_repository_id: str | None = None
    fork: Literal["untrusted_or_unknown"] = "untrusted_or_unknown"
    pull_number: int
    base_tip: Sha40
    merge_base: Sha40 | None = None
    head_commit: Sha40
    state: str = Field(max_length=40)
    observed_total: int | None = Field(default=None, ge=0)
    listed: int = Field(ge=0)
    pages: int = Field(ge=1)
    truncated: bool
    manifest_digest: Sha64
    attempts: tuple[UUID, ...]
    producer: str = Field(max_length=200)
    gaps: tuple[str, ...] = ()


class FrozenComparison(Contract):
    """Every input the review is bound to. A moved authority yields a different digest and a
    new run; previews and cursors bound to the old digest become stale."""

    origin: OriginKind
    origin_digest: Sha64
    base: SideRef
    head: SideRef
    pull_request: PullRequestBinding | None = None
    manifest: ManifestCompleteness
    metadata_only: bool
    introduction_claims: bool
    """False whenever a baseline is missing, only remotely observed, or (for a pull request) not
    shown to be the commit the branch started from."""
    producers: dict[str, str]
    gaps: tuple[str, ...] = ()
    digest: Sha64


class PathRow(Contract):
    ordinal: int = Field(ge=0)
    path: str = Field(max_length=1024)
    previous_path: str | None = Field(default=None, max_length=1024)
    change: ChangeKind
    status: PathStatus
    before_fingerprint: str | None = Field(default=None, max_length=80)
    after_fingerprint: str | None = Field(default=None, max_length=80)
    before_mode: str | None = Field(default=None, max_length=8)
    after_mode: str | None = Field(default=None, max_length=8)
    language: str | None = Field(default=None, max_length=20)
    eligibility: Eligibility
    parse_status: ParseStatus = "not_attempted"
    proof_coverage: ProofCoverage = "unassessed"
    source: Literal["local", "remote_observation", "patch", "build"]
    gap_reason: str | None = Field(default=None, max_length=80)


class Coverage(Contract):
    """Manifest completeness is reported separately from semantic, impact and execution
    coverage. A partial review never displays an unqualified clean result."""

    manifest: ManifestCompleteness
    listed_paths: int = Field(ge=0)
    observed_total: int | None = None
    unknown_paths: bool
    eligible: int = Field(ge=0)
    analyzed: int = Field(ge=0)
    semantic_ratio: float = Field(ge=0, le=1)
    impact: ImpactCoverage
    impact_frontier: int = Field(ge=0)
    execution: ExecutionCoverage
    slice_offset: int = Field(default=0, ge=0)
    continuation: str | None = None
    caps_reached: tuple[str, ...] = ()
    unassessed_paths: int = Field(default=0, ge=0, exclude_if=lambda v: not v)
    """Changed files that can affect behavior but that no detector read (for example SQL,
    configuration or an unsupported language)."""

    @property
    def complete(self) -> bool:
        return (
            self.manifest == "complete"
            and not self.unknown_paths
            and self.execution != "partial"
            and not self.unassessed_paths
            and self.analyzed == self.eligible
            and self.impact == "complete"
            and not self.caps_reached
        )


# ------------------------------------------------------------------ declarations and matches


class CallSite(Contract):
    name: str = Field(max_length=200)
    positional: int = Field(ge=0)
    keywords: tuple[str, ...] = ()
    star: bool = False
    line: int = Field(ge=0)
    column: int = Field(default=0, ge=0, exclude_if=lambda v: v == 0)
    shadowed: bool = Field(default=False, exclude_if=lambda v: not v)
    """The first name is a parameter or local variable, so its value is not known statically."""


class Parameter(Contract):
    name: str = Field(max_length=200)
    kind: Literal["positional", "positional_only", "keyword_only", "var_positional", "var_keyword"]
    required: bool


class GuardFact(Contract):
    """A check that rejects a request. ``atoms`` are the alternative reasons for rejection, each a
    set of conditions that must hold together; ``positional`` is the same with parameters numbered,
    so that renaming a parameter changes nothing."""

    topic: Literal["authorization", "validation", "path"]
    atoms: tuple[tuple[Sha64, ...], ...] = Field(max_length=32)
    positional: tuple[tuple[Sha64, ...], ...] = Field(default=(), max_length=32)
    line: int = Field(ge=0)


class TypeFacts(Contract):
    """What a class provides besides its declared members."""

    bases: tuple[str, ...] = Field(default=(), max_length=32)
    assigned: tuple[str, ...] = Field(default=(), max_length=256)
    """Names bound in the class body or on ``self``."""
    opaque: bool = False
    """A metaclass, decorator or ``__getattr__`` can add members that cannot be listed."""


class Declaration(Contract):
    """A review-local declaration observation. It belongs to this review and never rewrites the
    historical symbol catalog. ``key`` is unique within one side of one review."""

    key: Sha64
    side: Literal["base", "head"]
    path: str = Field(max_length=1024)
    file_fingerprint: str = Field(max_length=80)
    language: Literal["python", "typescript", "javascript"]
    name: str = Field(max_length=300)
    qualified_name: str = Field(max_length=600)
    kind: str = Field(max_length=40)
    role: Literal["callable", "type", "value"]
    parent: str | None = Field(default=None, max_length=600)
    exported: bool
    start: int = Field(ge=0)
    end: int = Field(ge=0)
    line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    parameters: tuple[Parameter, ...] | None = None
    returns: str | None = Field(default=None, max_length=400)
    exact_digest: Sha64
    syntax_digest: Sha64
    shingles: tuple[int, ...] = Field(default=(), max_length=128)
    identifiers: tuple[str, ...] = Field(default=(), max_length=256)
    literals: tuple[str, ...] = Field(default=(), max_length=256)
    calls: tuple[CallSite, ...] = Field(default=(), max_length=1024)
    raises: tuple[str, ...] = Field(default=(), max_length=64)
    guards: tuple[Sha64, ...] = Field(default=(), max_length=64)
    decorators: tuple[str, ...] = Field(default=(), max_length=32)
    value: str | None = Field(default=None, max_length=400)
    """A field's literal default (configuration declarations only)."""
    size: int = Field(default=0, ge=0, exclude_if=lambda v: v == 0)
    """Syntax nodes in the declaration; ``0`` when the producer did not count them."""
    checks: tuple[GuardFact, ...] = Field(default=(), max_length=64, exclude_if=lambda v: not v)
    type_facts: TypeFacts | None = Field(default=None, exclude_if=lambda v: v is None)

    @property
    def arity(self) -> int | None:
        if self.parameters is None:
            return None
        return sum(1 for item in self.parameters if item.kind == "positional")

    @property
    def required(self) -> int | None:
        if self.parameters is None:
            return None
        return sum(1 for item in self.parameters if item.required and item.kind == "positional")


class BoundName(Contract):
    """``local`` is bound to ``name`` of the imported module, or to the module when ``None``."""

    local: str = Field(max_length=200)
    name: str | None = Field(default=None, max_length=200)


class ImportFact(Contract):
    module: str = Field(max_length=1024)
    names: tuple[str, ...] = Field(default=(), max_length=128)
    level: int = Field(default=0, ge=0, le=64)
    line: int = Field(default=0, ge=0)
    bound: tuple[BoundName, ...] = Field(default=(), max_length=128, exclude_if=lambda v: not v)
    star: bool = Field(default=False, exclude_if=lambda v: not v)
    within: str | None = Field(default=None, max_length=600, exclude_if=lambda v: v is None)
    """Enclosing declaration of an import that is not at module level."""
    condition: Literal["guarded", "type_only"] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    """``guarded``: a failed import is handled. ``type_only``: it never runs."""

    def bindings(self) -> tuple[BoundName, ...]:
        """Local names, also for facts recorded before ``bound`` existed."""
        if self.bound or self.star:
            return self.bound
        if self.names:
            return tuple(BoundName(local=name, name=name) for name in self.names)
        return (BoundName(local=self.module),) if self.module and not self.level else ()


class NameUse(Contract):
    """A module-level name (or an attribute reached from it) that the code reads."""

    name: str = Field(max_length=400)
    line: int = Field(ge=0)
    within: str | None = Field(default=None, max_length=600)
    guarded: bool = False


class ExportFact(Contract):
    kind: Literal["named", "default", "reexport", "reexport_all", "commonjs"]
    name: str = Field(max_length=200)
    local: str | None = Field(default=None, max_length=200)
    source: str | None = Field(default=None, max_length=1024)


class ModuleFacts(Contract):
    """Everything a module binds at its top level besides declarations and imports. Only a module
    with these facts can show that a name is absent."""

    bound: tuple[str, ...] = Field(default=(), max_length=2048)
    exports: tuple[ExportFact, ...] = Field(default=(), max_length=1024)
    uses: tuple[NameUse, ...] = Field(default=(), max_length=4096)
    strings: tuple[str, ...] = Field(default=(), max_length=512)
    """Dotted names written as strings (patch targets, entry points, lazy imports)."""
    opaque: tuple[str, ...] = Field(default=(), max_length=8)
    """Why the bound names cannot be listed, for example a module ``__getattr__``."""


class FileFacts(Contract):
    side: Literal["base", "head"]
    path: str = Field(max_length=1024)
    fingerprint: str = Field(max_length=80)
    mode: str | None = None
    language: Literal["python", "typescript", "javascript"]
    status: ParseStatus
    producer: str = Field(max_length=200)
    declarations: tuple[Declaration, ...] = Field(default=(), max_length=2048)
    imports: tuple[ImportFact, ...] = Field(default=(), max_length=512)
    module_calls: tuple[CallSite, ...] = Field(default=(), max_length=512)
    operations: tuple[str, ...] = Field(default=(), max_length=64)
    """Destructive operations a migration's ``upgrade`` can reach, and destructive SQL that other
    code executes."""
    gaps: tuple[str, ...] = ()
    module_facts: ModuleFacts | None = Field(default=None, exclude_if=lambda v: v is None)


class Candidate(Contract):
    key: Sha64
    score: float = Field(ge=0, le=1)


class SignalScores(Contract):
    """Each signal is ``None`` when missing. Missing signals contribute no support."""

    structure: float | None = None
    signature: float | None = None
    neighborhood: float | None = None
    context: float | None = None

    def supporting(self) -> int:
        values = (self.structure, self.signature, self.neighborhood, self.context)
        return sum(1 for value in values if value is not None and value >= SIGNAL_SUPPORT)


class DeclarationMatch(Contract):
    ordinal: int = Field(ge=0)
    kind: MatchKind
    stage: Literal["exact", "calibrated", "none"]
    base: Sha64 | None = None
    head: Sha64 | None = None
    confidence: MatchConfidence
    score: float | None = Field(default=None, ge=0, le=1)
    lead: float | None = None
    signals: SignalScores | None = None
    candidates: tuple[Candidate, ...] = Field(default=(), max_length=20)
    note: str = "Scores are ranking heuristics, never probabilities or proof of equivalence."


# ------------------------------------------------------------------ impact


class WitnessPath(Contract):
    """A minimal reverse-dependency path from an unchanged caller to a changed declaration."""

    side: Literal["base", "head"]
    changed: Sha64
    nodes: tuple[str, ...] = Field(min_length=1, max_length=4)
    edges: tuple[str, ...] = Field(default=(), max_length=3)
    producer: str
    caller_unchanged: bool


class ImpactSummary(Contract):
    baseline_exposure: int = Field(ge=0)
    current_reachability: int = Field(ge=0)
    witnesses: tuple[WitnessPath, ...] = Field(default=(), max_length=256)
    frontier: tuple[str, ...] = Field(default=(), max_length=256)
    affected_tests: tuple[Json, ...] = Field(default=(), max_length=128)
    coverage: ImpactCoverage
    caps_reached: tuple[str, ...] = ()


# ------------------------------------------------------------------ findings


class Anchor(Contract):
    revision: str | None = Field(default=None, max_length=80)
    path: str = Field(max_length=1024)
    line: int | None = Field(default=None, ge=1)
    end_line: int | None = Field(default=None, ge=1)
    declaration: Sha64 | None = None


class EvidenceLink(Contract):
    """Review evidence. Provider, skill and comparison provenance live here, never in
    ``claims.v1``. ``lineage`` collapses repeated roots; model and remote text are never
    proof-eligible."""

    kind: EvidenceKind
    reference: str = Field(max_length=300)
    lineage: Sha64
    proof_eligible: bool
    detail: Json = Field(default_factory=dict)

    @model_validator(mode="after")
    def _proof(self) -> EvidenceLink:
        if self.kind in {"model_hypothesis", "remote_observation", "memory_note"} and (
            self.proof_eligible
        ):
            raise ValueError("Model, remote and memory text are never proof")
        return self


class Premise(Contract):
    """A mandatory premise of a finding and its native status."""

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{1,63}$")
    status: Literal["satisfied", "unresolved", "contradicted"]
    reason: str | None = Field(default=None, max_length=80)


class FindingDraft(Contract):
    """A detector's proposal before counterevidence and policy are applied."""

    rule: RuleId
    family: RuleFamily
    logical_anchor: str = Field(max_length=600)
    affected_contract: str = Field(max_length=300)
    failure_condition: str = Field(max_length=300)
    root_anchor: str = Field(max_length=600)
    before: Anchor | None = None
    after: Anchor | None = None
    affected: tuple[Anchor, ...] = Field(default=(), max_length=32)
    triggering: str = Field(max_length=400)
    expected: str = Field(max_length=400)
    observed: str = Field(max_length=400)
    introduced: Introduction
    severity: Severity
    proposed_class: EvidenceClass
    match_confidence: MatchConfidence
    basis: Literal["correspondence", "binding"] = "correspondence"
    """What the witness rests on: a pairing of two declarations, or a name or call resolved in the
    candidate itself. Only the first needs an exact pairing to be demonstrated."""
    premises: tuple[Premise, ...] = ()
    contrary: tuple[EvidenceLink, ...] = ()
    evidence: tuple[EvidenceLink, ...] = ()
    uncertainty: tuple[str, ...] = ()
    correction: str = Field(max_length=400)
    verification: str = Field(max_length=400)
    witnesses: tuple[WitnessPath, ...] = Field(default=(), max_length=8)


class Finding(Contract):
    id: UUID
    project: UUID
    review: UUID
    cause_fingerprint: Sha64
    root_cause: Sha64
    occurrence: Sha64
    rule: RuleId
    rule_version: int = Field(ge=1)
    family: RuleFamily
    logical_anchor: str
    affected_contract: str
    failure_condition: str
    before: Anchor | None = None
    after: Anchor | None = None
    affected: tuple[Anchor, ...] = ()
    triggering: str
    expected: str
    observed: str
    introduced: Introduction
    severity: Severity
    evidence_class: EvidenceClass
    match_confidence: MatchConfidence
    premises: tuple[Premise, ...] = ()
    counterevidence: tuple[EvidenceLink, ...] = ()
    evidence: tuple[EvidenceLink, ...] = ()
    independent_roots: int = Field(ge=0)
    uncertainty: tuple[str, ...] = ()
    correction: str
    verification: str
    witnesses: tuple[WitnessPath, ...] = ()
    diagnostic: str | None = Field(default=None, max_length=80)
    """Bounded reason when the claim is ``unsupported`` (omitted from findings and
    publication)."""
    history: HistoryState = "open"
    cause_version: str = Field(default=CAUSE_V1, max_length=40, exclude_if=lambda v: v == CAUSE_V1)
    created_at: datetime


class HistoryEntry(Contract):
    review: UUID
    cause_fingerprint: Sha64
    state: HistoryState
    previous_review: UUID | None = None
    previous_finding: UUID | None = None
    finding: UUID | None = None
    reason: str = Field(max_length=80)


# ------------------------------------------------------------------ rule registry


class RuleSpec(Contract):
    id: RuleId
    family: RuleFamily
    version: int = Field(ge=1)
    default_severity: Severity
    claim_limit: str
    exceptable: bool = True
    native_witness: bool
    """Whether a native evaluator can produce a witness for a demonstrated violation."""


def _rule(
    ident: str,
    family: RuleFamily,
    severity: Severity,
    limit: str,
    *,
    witness: bool,
    exceptable: bool = True,
    version: int = 2,
) -> RuleSpec:
    return RuleSpec(
        id=ident,
        family=family,
        version=version,
        default_severity=severity,
        claim_limit=limit,
        native_witness=witness,
        exceptable=exceptable,
    )


RULES: Final[dict[str, RuleSpec]] = {
    rule.id: rule
    for rule in (
        _rule(
            "api.removed_declaration",
            "api",
            "high",
            "Demonstrated when a name read in the candidate no longer binds and did bind in the "
            "baseline. Dynamic dispatch, reflection and external consumers stay unassessed.",
            witness=True,
        ),
        _rule(
            "api.signature_compatibility",
            "api",
            "high",
            "Demonstrated for Python when a resolved call in the candidate cannot bind its "
            "arguments. JavaScript accepts any argument count, and TypeScript needs a type "
            "checker, so both stay advisory.",
            witness=True,
        ),
        _rule(
            "architecture.prohibited_dependency",
            "architecture",
            "medium",
            "A new prohibited import proves a rule violation, not a runtime failure. An import "
            "that cannot be resolved leaves the rule undetermined, never satisfied.",
            witness=True,
        ),
        _rule(
            "persistence.destructive_migration",
            "persistence",
            "high",
            "Operations that upgrade can reach. Syntax alone cannot establish data loss or "
            "deployment order.",
            witness=False,
        ),
        _rule(
            "configuration.default_changed",
            "configuration",
            "medium",
            "A changed default is observed; downstream effect needs its readers.",
            witness=False,
        ),
        _rule(
            "security.guard_removed",
            "security",
            "medium",
            "Authorization, validation and path checks only. An absent local check may be "
            "enforced elsewhere.",
            witness=False,
        ),
        _rule(
            "behavior.constant_changed",
            "behavior",
            "low",
            "A changed literal is observed; its behavioral effect is not proven.",
            witness=False,
        ),
        _rule(
            "behavior.error_path_changed",
            "behavior",
            "medium",
            "Changed raised types are observed; handlers may still cover them.",
            witness=False,
        ),
        _rule(
            "tests.paired_regression",
            "tests",
            "high",
            "Only a trustworthy paired check (baseline satisfied, candidate violated under "
            "comparable conditions) establishes an introduced failure.",
            witness=True,
        ),
        _rule(
            "model.hypothesis",
            "model",
            "low",
            "A model hypothesis guides inspection; it is never proof.",
            witness=False,
            version=1,
        ),
    )
}
SYSTEM_RESTRICTIONS: Final[tuple[str, ...]] = (
    "UNSUPPORTED_NEVER_PUBLISHED",
    "MODEL_TEXT_NEVER_PROOF",
    "REMOTE_TEXT_NEVER_PROOF",
    "MISSING_BASELINE_NEVER_A_PASS",
    "EDITED_MOVE_NEVER_SOLE_BLOCKING_PROOF",
    "PUBLICATION_REQUIRES_APPROVAL",
    "DISCLOSURE_CONSTRAINTS_NOT_EXCEPTABLE",
)


def rule(ident: str) -> RuleSpec:
    spec = RULES.get(ident)
    if spec is None:
        raise review_error("unsupported_contract", "REVIEW_RULE_UNKNOWN")
    return spec


# ------------------------------------------------------------------ policy (review-policy.v1)


class MinimumCoverage(Contract):
    manifest: Literal["complete", "truncated", "any"] = "complete"
    semantic_ratio: float = Field(default=1.0, ge=0, le=1)
    impact: Literal["complete", "partial", "any"] = "partial"


class ExceptionRules(Contract):
    allowed: bool = True
    max_days: int = Field(default=30, ge=1, le=180)
    families: tuple[RuleFamily, ...] = ()
    """Empty means every family whose rules are exceptable."""


class ReviewPolicyBody(Contract):
    """``review-policy.v1``. Immutable once proposed; a change is a new revision."""

    schema_version: Literal["review-policy.v1"] = POLICY_SCHEMA
    scope: tuple[Glob, ...] = Field(default=("**",), min_length=1, max_length=50)
    enabled_rules: tuple[RuleId, ...] = Field(min_length=1, max_length=len(RULES))
    mandatory_rules: dict[RuleId, int] = Field(default_factory=dict, max_length=len(RULES))
    severity_threshold: Severity = "high"
    allowed_evidence: tuple[EvidenceClass, ...] = ("demonstrated", "supported_risk")
    minimum_coverage: MinimumCoverage = MinimumCoverage()
    paired_execution_rules: tuple[RuleId, ...] = ()
    exception_rules: ExceptionRules = ExceptionRules()
    publication_requires_approval: Literal[True] = True
    reason: str = Field(min_length=1, max_length=400)

    @field_validator("scope")
    @classmethod
    def _scope(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(safe_glob(item) for item in value)

    @model_validator(mode="after")
    def _consistent(self) -> ReviewPolicyBody:
        enabled = set(self.enabled_rules)
        if len(enabled) != len(self.enabled_rules):
            raise ValueError("REVIEW_POLICY_DUPLICATE_RULE")
        for ident in enabled | set(self.mandatory_rules) | set(self.paired_execution_rules):
            if ident not in RULES:
                raise ValueError("REVIEW_POLICY_UNKNOWN_RULE")
        if not set(self.mandatory_rules) <= enabled:
            raise ValueError("REVIEW_POLICY_MANDATORY_NOT_ENABLED")
        if not set(self.paired_execution_rules) <= enabled:
            raise ValueError("REVIEW_POLICY_PAIRED_RULE_NOT_ENABLED")
        for ident, version in self.mandatory_rules.items():
            # A stored policy may name an earlier version; ``parse_policy`` refuses it in a new one.
            if not 1 <= version <= RULES[ident].version:
                raise ValueError("REVIEW_POLICY_RULE_VERSION_MISMATCH")
        if "model.hypothesis" in self.mandatory_rules:
            raise ValueError("REVIEW_POLICY_MODEL_RULE_CANNOT_BE_MANDATORY")
        if "unsupported" in self.allowed_evidence:
            raise ValueError("REVIEW_POLICY_PROOF_BYPASS")
        if not self.allowed_evidence or len(set(self.allowed_evidence)) != len(
            self.allowed_evidence
        ):
            raise ValueError("REVIEW_POLICY_EVIDENCE_INVALID")
        if "demonstrated" not in self.allowed_evidence:
            raise ValueError("REVIEW_POLICY_THRESHOLD_INCONSISTENT")
        if self.minimum_coverage.manifest == "any" and self.minimum_coverage.semantic_ratio >= 1:
            raise ValueError("REVIEW_POLICY_THRESHOLD_INCONSISTENT")
        families = set(self.exception_rules.families)
        if families & {"model"} and not self.exception_rules.allowed:
            raise ValueError("REVIEW_POLICY_THRESHOLD_INCONSISTENT")
        if self.exception_rules.families and not self.exception_rules.allowed:
            raise ValueError("REVIEW_POLICY_THRESHOLD_INCONSISTENT")
        return self


class ReviewPolicy(Contract):
    id: UUID
    project: UUID
    revision: int = Field(ge=1)
    author: str = Field(max_length=120)
    auth_channel: Literal["terminal", "paired_browser"]
    effective_at: datetime
    body: ReviewPolicyBody
    digest: Sha64
    state: PolicyState = "proposed"
    activated_at: datetime | None = None
    superseded_at: datetime | None = None
    created_at: datetime
    record_revision: int = Field(default=1, ge=1)


def policy_digest(
    project: UUID, revision: int, author: str, effective: datetime, body: ReviewPolicyBody
) -> str:
    return review_digest(
        {
            "project": str(project),
            "revision": revision,
            "author": author,
            "effective_at": effective.isoformat(),
            "body": body.model_dump(mode="json"),
        },
        domain=POLICY_SCHEMA,
    )


class ReviewException(Contract):
    """A scoped exception. It cannot override disclosure or safety constraints, it applies only
    under the recorded policy revision, and it never transfers across uncertain matches."""

    id: UUID
    project: UUID
    schema_version: Literal["review-exception.v1"] = EXCEPTION_SCHEMA
    owner: str = Field(min_length=1, max_length=120)
    reason: str = Field(min_length=1, max_length=400)
    cause_fingerprint: Sha64
    rule: RuleId
    policy: UUID
    policy_revision: int = Field(ge=1)
    expires_at: datetime
    digest: Sha64
    state: ExceptionState = "proposed"
    activated_at: datetime | None = None
    created_at: datetime
    record_revision: int = Field(default=1, ge=1)

    def active_at(self, at: datetime) -> bool:
        return self.state == "active" and self.expires_at > at


def exception_digest(
    project: UUID,
    owner: str,
    reason: str,
    fingerprint: str,
    rule_id: str,
    policy: UUID,
    policy_revision: int,
    expires: datetime,
) -> str:
    return review_digest(
        {
            "project": str(project),
            "owner": owner,
            "reason": reason,
            "fingerprint": fingerprint,
            "rule": rule_id,
            "policy": str(policy),
            "policy_revision": policy_revision,
            "expires_at": expires.isoformat(),
        },
        domain=EXCEPTION_SCHEMA,
    )


# ------------------------------------------------------------------ evaluation


class FindingDecision(Contract):
    finding: UUID
    disposition: Disposition
    reasons: tuple[str, ...] = ()
    exception: UUID | None = None


class Recommendation(Contract):
    """Policy outcome. Always lists every matched rule and every withholding reason. A partial
    review never yields clearance."""

    outcome: Outcome
    clearance: Literal["cleared", "withheld"]
    policy: UUID | None = None
    policy_revision: int | None = None
    policy_digest: Sha64 | None = None
    system_restrictions: tuple[str, ...] = SYSTEM_RESTRICTIONS
    matched_rules: tuple[str, ...] = ()
    withheld: tuple[str, ...] = ()
    decisions: tuple[FindingDecision, ...] = ()
    enforcement: Enforcement = Field(default="enforced", exclude_if=lambda v: v == "enforced")
    """Rows recorded before this field existed were all enforced."""
    would_block: tuple[UUID, ...] = Field(default=(), exclude_if=lambda v: not v)
    """Findings the policy would block, but advisory mode does not."""
    limits: tuple[str, ...] = Field(default=(), exclude_if=lambda v: not v)
    order: tuple[str, ...] = (
        "system_restrictions",
        "mandatory_project_rules",
        "evidence_and_coverage",
        "severity",
    )


# ------------------------------------------------------------------ runs


class ReviewRun(Contract):
    id: UUID
    project: UUID
    request_id: UUID
    origin: OriginKind
    series: str | None = Field(default=None, pattern=_SERIES)
    previous_review: UUID | None = None
    comparison: FrozenComparison
    state: RunState
    matcher_mode: MatcherMode
    limits: ReviewLimits = DEFAULT_LIMITS
    usage: ReviewUsage = ReviewUsage()
    coverage: Coverage
    impact: ImpactSummary
    recommendation: Recommendation
    counts: dict[str, int] = Field(default_factory=dict)
    cache_key: Sha64
    model_pass: Literal["off", "not_configured", "validated"] = "off"
    rule_set: Json = Field(default_factory=dict)
    """The owner architecture rule revision used on both sides (version and digest)."""
    evaluated: dict[str, str] = Field(default_factory=dict)
    """Rule ID -> ``evaluated`` or the bounded reason it could not be evaluated."""
    paired_evidence: bool = False
    analyzed_paths: tuple[str, ...] = Field(default=(), max_length=128)
    gaps: tuple[str, ...] = ()
    created_at: datetime
    revision: int = Field(default=1, ge=1)


# ------------------------------------------------------------------ publication


class InlineCoordinate(Contract):
    finding: UUID
    path: str = Field(max_length=1024)
    line: int | None = Field(default=None, ge=1)
    placement: Literal["inline", "summary_reference"]
    reason: str | None = Field(default=None, max_length=80)


class Publication(Contract):
    """One human-approved, commit-pinned GitHub review. A changed policy or commit requires a
    fresh decision and preview; a concurrent push is recorded as ``published_stale`` and never
    silently republished or dismissed."""

    id: UUID
    project: UUID
    request_id: UUID
    review: UUID
    policy: UUID
    policy_revision: int
    policy_digest: Sha64
    connection: UUID
    repository: str
    pull_number: int
    commit: Sha40
    event: ReviewEvent
    findings: tuple[UUID, ...]
    inline: tuple[InlineCoordinate, ...] = ()
    body: str = Field(max_length=65_536)
    body_digest: Sha64
    external_preview: UUID
    external_preview_digest: Sha64
    external_attempt: UUID | None = None
    state: PublicationState = "previewed"
    observed_head: str | None = None
    code: str | None = None
    digest: Sha64
    created_at: datetime
    updated_at: datetime
    revision: int = Field(default=1, ge=1)

    def binding(self) -> Json:
        return {
            "review": str(self.review),
            "policy": str(self.policy),
            "policy_revision": self.policy_revision,
            "policy_digest": self.policy_digest,
            "connection": str(self.connection),
            "repository": self.repository,
            "pull_number": self.pull_number,
            "commit": self.commit,
            "event": self.event,
            "findings": [str(item) for item in self.findings],
            "inline": [item.model_dump(mode="json") for item in self.inline],
            "body_digest": self.body_digest,
            "external_preview": str(self.external_preview),
            "external_preview_digest": self.external_preview_digest,
        }


def publication_digest(binding: Json) -> str:
    return review_digest(binding, domain=PUBLICATION_VERSION)


# ------------------------------------------------------------------ audit and idempotency


class ReviewAuditEvent(Contract):
    id: UUID
    project: UUID
    at: datetime
    actor: str
    auth_channel: Literal["terminal", "paired_browser", "system"]
    operator_trust: Literal["local_operator_is_project_owner"] = OPERATOR_TRUST
    action: str = Field(pattern=r"^[a-z][a-z0-9_.]{0,79}$")
    subject_kind: Literal["review", "policy", "exception", "publication", "finding"]
    subject_id: UUID | None
    decision: Literal["allowed", "denied", "recorded"]
    code: str = Field(pattern=r"^[A-Z0-9_]{1,80}$")
    references: Json = Field(default_factory=dict)
    """Digests, counts and opaque IDs only; never source text, finding prose or remote
    payloads."""


class StoredResponse(Contract):
    request_id: UUID
    operation: str
    content_hash: str
    response: Json


# ------------------------------------------------------------------ fingerprints


def normalize_condition(value: str) -> str:
    """Lower-case, whitespace-collapsed failure condition. Source text never enters it."""
    return re.sub(r"\s+", " ", value.strip().lower())[:300]


def cause_fingerprint(
    family: str, project: UUID, anchor: str, contract: str, condition: str
) -> str:
    """Stable cause identity (SARIF partial-fingerprint style) over rule family, project,
    logical anchor, affected contract and normalized failure condition. The anchor names the
    module, so two functions called ``main`` are two causes. Revision and span belong to the
    occurrence. Causes recorded as ``review-cause.v1`` had no module and never equal these."""
    return review_digest(
        [family, str(project), anchor, contract, normalize_condition(condition)],
        domain=CAUSE_VERSION,
    )


def occurrence_fingerprint(cause: str, review: UUID, anchor: Anchor | None) -> str:
    return review_digest(
        [cause, str(review), anchor.model_dump(mode="json") if anchor else None],
        domain="review-occurrence.v1",
    )


def root_cause_fingerprint(project: UUID, root_anchor: str) -> str:
    """Groups symptoms under one structural root (a changed declaration or edge), never by
    similar text."""
    return review_digest([str(project), root_anchor], domain="review-root-cause.v1")


def lineage(*parts: object) -> str:
    return review_digest(list(parts), domain="review-lineage.v1")


def bounded(value: JsonValue, limit: int) -> JsonValue:
    """Truncate a text value for display records (never for digests)."""
    if isinstance(value, str) and len(value) > limit:
        return value[:limit]
    return value
