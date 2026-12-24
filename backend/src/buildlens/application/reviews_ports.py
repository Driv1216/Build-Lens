"""Typed ports for Stage 37 semantic review. Infrastructure implements each one.

* :class:`ReviewStore` - PostgreSQL persistence (short transactions, CAS transitions).
* :class:`SnapshotSource` - admitted local snapshot inventory and verified exact bytes, through
  the existing allowlisted native dispatcher.
* :class:`BuildSource` - a sealed Build baseline and retained checkpoint of the same run.
* :class:`SourceParser` - review-local declaration facts (Python ``ast`` and the pinned
  Tree-sitter JS/TS grammars). Parsing never executes source.
* :class:`PullRequestReads` - completed Stage 35 GitHub reads and governed publication
  through the Wave 1 :class:`~buildlens.application.external_actions.ExternalService`.
* :class:`RuleSource` - the owner's immutable architecture rule revision.
* :class:`MergeBases` - optional. Without it a pull request review never claims that a
  difference was introduced.
* :class:`ExecutionEvidence`, :class:`DecisionMemory` and :class:`ModelHypotheses` - optional.
  Without them the full local route still works (execution coverage ``none``, no decision notes,
  model pass ``not_configured``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from buildlens.application.external_actions import Actor
from buildlens.application.external_ports import Page
from buildlens.domain.architecture_rules import RuleSet
from buildlens.domain.reviews import (
    ComparisonOrigin,
    Declaration,
    DeclarationMatch,
    FileFacts,
    Finding,
    FrozenComparison,
    HistoryEntry,
    PathRow,
    Publication,
    ReviewAuditEvent,
    ReviewException,
    ReviewPolicy,
    ReviewRun,
    StoredResponse,
)
from buildlens.domain.tools import Json


@dataclass(frozen=True, slots=True)
class TreeEntry:
    """One file of a comparison side. ``fingerprint`` is the sha256 of exact bytes."""

    path: str
    fingerprint: str | None
    mode: str | None = None
    size: int | None = None
    content: Literal["text", "binary", "unknown"] = "unknown"
    excluded: bool = False
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class SideTree:
    authority: Literal["snapshot", "build_checkpoint", "patch_overlay"]
    identifier: str
    entries: Mapping[str, TreeEntry]
    complete: bool
    commit: str | None = None
    dirty: bool | None = None
    gaps: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SourceBytes:
    data: bytes
    fingerprint: str
    receipt: str | None = None
    """Opaque native receipt reference, when the read went through the dispatcher."""


class Clock(Protocol):
    def now(self) -> datetime: ...


class SnapshotSource(Protocol):
    def tree(self, project: UUID, snapshot: UUID, limit: int) -> SideTree: ...

    def read(self, project: UUID, snapshot: UUID, path: str, limit: int) -> SourceBytes: ...


class MergeBases(Protocol):
    def merge_base(self, project: UUID, snapshot: UUID, base: str, head: str) -> str | None:
        """The single common ancestor of two commits, read from the snapshot's local clone.
        ``None`` when a commit is missing there or there are several ancestors."""
        ...


class BuildSource(Protocol):
    def sealed(self, project: UUID, run: UUID, checkpoint: str) -> tuple[SideTree, SideTree]:
        """``(baseline, checkpoint)``; the checkpoint must be retained by the same run."""
        ...

    def read(
        self, project: UUID, run: UUID, checkpoint: str, path: str, limit: int
    ) -> SourceBytes: ...


class SourceParser(Protocol):
    @property
    def producer(self) -> str: ...

    def language(self, path: str) -> str | None: ...

    def parse(
        self, side: Literal["base", "head"], path: str, data: bytes, mode: str | None
    ) -> FileFacts: ...


@dataclass(frozen=True, slots=True)
class PullRequestObservation:
    """A completed Stage 35 ``github.pull_request`` read (remote observation)."""

    attempt: UUID
    connection: UUID
    repository: str
    pull_number: int
    state: str
    head_commit: str
    base_tip: str
    changed_files: int | None
    observed: Json


@dataclass(frozen=True, slots=True)
class FilePage:
    attempt: UUID
    connection: UUID
    pull_number: int
    page: int
    rows: tuple[Json, ...]
    gaps: tuple[str, ...]
    continuation: str | None


class PullRequestReads(Protocol):
    async def pull_request(self, project: UUID, attempt: UUID) -> PullRequestObservation: ...

    async def file_page(self, project: UUID, attempt: UUID) -> FilePage: ...

    async def connection_revision(self, project: UUID, connection: UUID) -> tuple[int, str]:
        """``(revision, approved resource)`` of the Stage 35 connection."""
        ...

    async def preview_review(
        self,
        project: UUID,
        actor: Actor,
        request_id: UUID,
        connection: UUID,
        connection_revision: int,
        arguments: Json,
        evidence: Sequence[str],
    ) -> Json: ...

    async def approve(
        self,
        project: UUID,
        actor: Actor,
        preview: UUID,
        preview_digest: str,
        request_id: UUID,
    ) -> Json: ...

    async def attempt(self, project: UUID, attempt: UUID) -> Json: ...


class RuleSource(Protocol):
    def current(self, project: UUID) -> RuleSet | None: ...


@dataclass(frozen=True, slots=True)
class PairedCheck:
    """One check that a trusted runner executed on the candidate and, when ``baseline`` is not
    ``unavailable``, on the exact baseline of the comparison under the same conditions."""

    requirement: str
    rule: str
    baseline: Literal["satisfied", "violated", "unavailable"]
    candidate: Literal["satisfied", "violated", "unavailable"]
    comparable: bool
    receipt: str
    path: str | None = None
    environment: str | None = None


class ExecutionEvidence(Protocol):
    def paired_checks(
        self, project: UUID, comparison: FrozenComparison, origin: ComparisonOrigin
    ) -> Sequence[PairedCheck]:
        """Only receipts bound to exactly this baseline and candidate. Evidence that cannot be
        authenticated is left out, never returned as a passing check."""
        ...


@dataclass(frozen=True, slots=True)
class ScreenedContext:
    """The only material a separately approved model pass may receive."""

    hunks: tuple[Json, ...]
    contracts: tuple[Json, ...]
    paths: tuple[Json, ...]
    contrary: tuple[Json, ...]
    references: frozenset[str] = field(default_factory=frozenset)


class ModelHypotheses(Protocol):
    async def hypothesize(self, context: ScreenedContext) -> Sequence[Json]: ...


@dataclass(frozen=True, slots=True)
class DecisionNote:
    """Accepted project memory at the review cutoff. It explains intent; it never enforces."""

    reference: str
    summary: str
    paths: tuple[str, ...]


class DecisionMemory(Protocol):
    def notes(
        self, project: UUID, paths: Sequence[str], cutoff: datetime
    ) -> Sequence[DecisionNote]: ...


class ReviewStore(Protocol):
    def stored_response(
        self, project: UUID, request_id: UUID, operation: str
    ) -> StoredResponse | None: ...

    def store_response(self, project: UUID, response: StoredResponse) -> StoredResponse: ...

    def append_audit(self, event: ReviewAuditEvent) -> None: ...

    def list_audit(self, project: UUID, cursor: str | None, limit: int) -> Page: ...

    def insert_review(
        self,
        run: ReviewRun,
        paths: Sequence[PathRow],
        declarations: Sequence[Declaration],
        matches: Sequence[DeclarationMatch],
        findings: Sequence[Finding],
        history: Sequence[HistoryEntry],
        audit: ReviewAuditEvent,
    ) -> ReviewRun: ...

    def review(self, project: UUID, review: UUID) -> ReviewRun: ...

    def reviews(self, project: UUID, cursor: str | None, limit: int) -> Page: ...

    def latest_in_series(self, project: UUID, series: str) -> ReviewRun | None: ...

    def recent_reviews(self, project: UUID, limit: int) -> list[ReviewRun]: ...

    def paths(
        self, project: UUID, review: UUID, after: int, limit: int, status: str | None
    ) -> list[PathRow]: ...

    def declarations(
        self, project: UUID, review: UUID, after: str, limit: int, side: str | None
    ) -> list[Declaration]: ...

    def matches(
        self, project: UUID, review: UUID, after: int, limit: int, kind: str | None
    ) -> list[DeclarationMatch]: ...

    def findings(self, project: UUID, review: UUID) -> list[Finding]: ...

    def finding(self, project: UUID, finding: UUID) -> Finding: ...

    def history(self, project: UUID, review: UUID) -> list[HistoryEntry]: ...

    def cause_history(self, project: UUID, fingerprint: str, limit: int) -> list[Finding]: ...

    # policies
    def next_policy_revision(self, project: UUID) -> int: ...

    def insert_policy(self, policy: ReviewPolicy, audit: ReviewAuditEvent) -> ReviewPolicy: ...

    def policy(self, project: UUID, policy: UUID) -> ReviewPolicy: ...

    def policies(self, project: UUID, cursor: str | None, limit: int) -> Page: ...

    def active_policy(self, project: UUID) -> ReviewPolicy | None: ...

    def activate_policy(
        self,
        project: UUID,
        policy: UUID,
        expected_revision: int,
        at: datetime,
        audit: ReviewAuditEvent,
    ) -> ReviewPolicy: ...

    # exceptions
    def insert_exception(
        self, item: ReviewException, audit: ReviewAuditEvent
    ) -> ReviewException: ...

    def exception(self, project: UUID, exception: UUID) -> ReviewException: ...

    def exceptions(self, project: UUID, policy: UUID | None) -> list[ReviewException]: ...

    def activate_exception(
        self,
        project: UUID,
        exception: UUID,
        expected_revision: int,
        at: datetime,
        audit: ReviewAuditEvent,
    ) -> ReviewException: ...

    # publications
    def insert_publication(self, item: Publication, audit: ReviewAuditEvent) -> Publication: ...

    def publication(self, project: UUID, publication: UUID) -> Publication: ...

    def publications(self, project: UUID, review: UUID) -> list[Publication]: ...

    def update_publication(
        self, item: Publication, expected_revision: int, audit: ReviewAuditEvent
    ) -> Publication: ...
