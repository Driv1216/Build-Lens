"""Stage 37 semantic review and project enforcement service.

One review run freezes one comparison (a pair of admitted snapshots, a sealed Build baseline and
retained checkpoint, an exact Stage 16 patch over an admitted snapshot, or a GitHub pull request
observed through completed Stage 35 reads), analyzes one bounded slice of it and records what
changed, who could be affected and what evidence would justify acting on it.

Pipeline per slice (all native, deterministic and offline):

1. intake and manifest (``reviews_intake``) - each origin uses its existing authority;
2. bounded slice selection by a version-bound cursor (64 source files by default);
3. review-local parsing (``SourceParser``), then a search of every candidate source for the names
   whose contract changed (``reviews_context``), which chooses the unchanged files to read;
4. the pure pipeline of ``reviews_engine``: declaration matching in ``exact`` or ``calibrated``
   mode, reverse-dependency impact and test selection, deterministic detectors, counterevidence
   and adjudication;
5. an optional, separately requested model hypothesis pass that only sees screened context and
   whose citations native code reacquires (never proof, never severity, never publication);
6. findings, cross-review history (``open``/``recurring``/``resolved``/``unassessed``) and the
   project policy recommendation (``reviews_policy``). ``ReviewSettings.enforcement`` is
   ``advisory`` until review precision is demonstrated: nothing blocks and no review requests
   changes on a pull request.

Policies are immutable ``review-policy.v1`` revisions: a paired browser can propose and dry-run
preview them; only the terminal operator activates one or approves an exception for the exact
displayed digest. Publication is human approved, commit pinned and sent only through the Wave 1
:class:`~buildlens.application.external_actions.ExternalService`. A concurrent push detected by
the post-send recheck is recorded as ``published_stale``; a lost response stays
``delivery_unknown`` until reconciled. Nothing is ever republished, dismissed or carried to a
new commit automatically.

Reviews are deliberately not part of the generic LangGraph dispatcher.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Literal, TypeVar
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from buildlens.application.external_actions import Actor
from buildlens.application.external_ports import Page
from buildlens.application.reviews_context import MentionIndex, Search, changes, search
from buildlens.application.reviews_contracts import bind_arguments
from buildlens.application.reviews_detectors import screened_context, validate_hypotheses
from buildlens.application.reviews_engine import (
    EngineInput,
    EngineResult,
    analyze,
    coverage_of,
    has_paired_evidence,
)
from buildlens.application.reviews_facts import DetectorReport
from buildlens.application.reviews_impact import SideGraph
from buildlens.application.reviews_intake import (
    Intake,
    decode_cursor,
    encode_cursor,
    freeze,
    git_blob_sha,
    local_manifest,
    module_configs,
    pull_request_binding,
    reconcile_provider,
    reconcile_side,
    remote_rows,
    select_slice,
    side_ref,
)
from buildlens.application.reviews_matcher import MatchResult, match
from buildlens.application.reviews_policy import (
    build_findings,
    carry_history,
    evaluate,
    inline_coordinates,
    parse_policy,
    preview,
    render_body,
    still_open,
)
from buildlens.application.reviews_ports import (
    BuildSource,
    Clock,
    DecisionMemory,
    DecisionNote,
    ExecutionEvidence,
    FilePage,
    MergeBases,
    ModelHypotheses,
    PairedCheck,
    PullRequestObservation,
    PullRequestReads,
    ReviewStore,
    RuleSource,
    SideTree,
    SnapshotSource,
    SourceBytes,
    SourceParser,
    TreeEntry,
)
from buildlens.domain.architecture_rules import RuleSet
from buildlens.domain.external import ExternalError, Json
from buildlens.domain.impact_patch import (
    MAX_SOURCE_BYTES,
    PatchRejected,
    apply_patch,
    parse_patch,
)
from buildlens.domain.reviews import (
    DEFAULT_LIMITS,
    MAX_PATCH_REVIEW_FILES,
    PUBLISHABLE_CLASSES,
    RULES,
    BuildOrigin,
    Coverage,
    Declaration,
    FileFacts,
    Finding,
    FindingDraft,
    FrozenComparison,
    ImpactSummary,
    ManifestCompleteness,
    MatcherMode,
    PatchOrigin,
    PathRow,
    Publication,
    PublicationState,
    PullRequestOrigin,
    Recommendation,
    ReviewAuditEvent,
    ReviewEvent,
    ReviewException,
    ReviewLimits,
    ReviewPolicy,
    ReviewRun,
    ReviewUsage,
    RunState,
    SnapshotPairOrigin,
    StoredResponse,
    exception_digest,
    policy_digest,
    publication_digest,
    review_digest,
    review_error,
)
from buildlens.domain.source import ContentRejectedError, screen_content

T = TypeVar("T")
Origin = SnapshotPairOrigin | BuildOrigin | PatchOrigin | PullRequestOrigin
SubjectKind = Literal["review", "policy", "exception", "publication", "finding"]
_MAX_DECLARATIONS = 4096
_MAX_CARRIED = 200
_TREE_ENTRIES = 20_000
_PREVIEW_EXAMPLES = 20
_PUBLISHABLE_DISPOSITIONS = frozenset({"blocking", "advisory", "existing_debt"})


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


def _code(value: str) -> str:
    cleaned = "".join(char if char.isalnum() else "_" for char in value.upper())
    return (cleaned or "UNKNOWN")[:80]


@dataclass(frozen=True, slots=True)
class ReviewSettings:
    enabled: bool = False
    external_enabled: bool = False
    publication_enabled: bool = False
    matcher_mode: MatcherMode = "exact"
    enforcement: Literal["advisory"] = field(default="advisory", init=False)
    limits: ReviewLimits = DEFAULT_LIMITS


@dataclass
class _PullRequestInput:
    observation: PullRequestObservation
    pages: list[FilePage]
    connection_revision: int
    resource: str


@dataclass
class _Analysis:
    intake: Intake
    rows: list[PathRow]
    offset: int
    following: int | None
    base_files: dict[str, FileFacts] = field(default_factory=dict)
    head_files: dict[str, FileFacts] = field(default_factory=dict)
    engine: EngineResult | None = None
    """``None`` for a review of metadata only."""
    report: DetectorReport = field(default_factory=DetectorReport)
    search: Search = field(default_factory=Search)
    usage: ReviewUsage = field(default_factory=ReviewUsage)
    caps: set[str] = field(default_factory=set)
    gaps: list[str] = field(default_factory=list)
    analyzed: list[str] = field(default_factory=list)
    paired: Sequence[PairedCheck] = ()
    rule_set: RuleSet | None = None

    @property
    def matches(self) -> MatchResult:
        return self.engine.matches if self.engine is not None else MatchResult()

    @property
    def impact(self) -> ImpactSummary:
        if self.engine is not None:
            return self.engine.impact
        return ImpactSummary(baseline_exposure=0, current_reachability=0, coverage="none")


def _still_fails(item: Finding, result: EngineResult | None) -> bool | None:
    """Whether a carried API finding still holds in this candidate. ``None`` when its consumers
    were not analyzed."""
    if result is None:
        return None
    head = result.facts.head
    consumers = {anchor.path for anchor in item.affected}
    known = result.given.head_paths
    if (
        not consumers
        or result.given.comparison.manifest != "complete"
        or len(item.affected) >= 32
        or any(
            path in known and (path not in head or head[path].status != "parsed")
            for path in consumers
        )
    ):
        return None
    graph = result.facts.head_graph
    if item.rule == "api.removed_declaration":
        label = item.affected_contract.partition(":")[2].rsplit(".", 1)[-1]
        names = [
            reference
            for reference in graph.references
            if reference.path in consumers and label in reference.name.split(".")
        ]
        if any(reference.binding.status == "missing" for reference in names):
            return True
        return None if any(entry.binding.status == "unknown" for entry in names) else False
    return _call_still_fails(item, graph, consumers)


def _call_still_fails(item: Finding, graph: SideGraph, consumers: set[str]) -> bool | None:
    label = item.affected_contract.partition(":")[2]
    path = item.after.path if item.after is not None else None
    targets = [
        found
        for found in graph.declarations.values()
        if found.qualified_name == label and found.path == path
    ]
    if len(targets) != 1:
        return None
    if any(
        name.endswith(targets[0].name)
        for owner, names in graph.unresolved.items()
        if graph.owner(owner) in consumers
        for name in names
    ):
        return None
    sites_to_check = [
        site
        for (callee, caller), sites in graph.sites.items()
        if callee == targets[0].key and (graph.owner(caller) or "") in consumers
        for site in sites
    ]
    if any(site.star for site in sites_to_check) or targets[0].parameters is None:
        return None
    return any(bind_arguments(site, targets[0].parameters) is not None for site in sites_to_check)


class ReviewService:
    def __init__(
        self,
        store: ReviewStore,
        snapshots: SnapshotSource,
        parser: SourceParser,
        rules: RuleSource,
        settings: ReviewSettings,
        *,
        builds: BuildSource | None = None,
        pull_requests: PullRequestReads | None = None,
        execution: ExecutionEvidence | None = None,
        model: ModelHypotheses | None = None,
        memory: DecisionMemory | None = None,
        merge_bases: MergeBases | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._store = store
        self._snapshots = snapshots
        self._parser = parser
        self._rules = rules
        self._settings = settings
        self._builds = builds
        self._pull_requests = pull_requests
        self._execution = execution
        self._model = model
        self._memory = memory
        self._merge_bases = merge_bases
        self._mentions = MentionIndex()
        self._clock = clock or SystemClock()

    # ------------------------------------------------------------------ shared

    def _enabled(self) -> None:
        if not self._settings.enabled:
            raise review_error("disabled", "REVIEWS_DISABLED")

    async def _db(self, call: Callable[..., T], *args: object) -> T:
        return await asyncio.to_thread(call, *args)

    def _event(
        self,
        project: UUID,
        actor: Actor | None,
        action: str,
        kind: SubjectKind,
        subject: UUID | None,
        decision: Literal["allowed", "denied", "recorded"],
        code: str,
        references: Json | None = None,
    ) -> ReviewAuditEvent:
        return ReviewAuditEvent(
            id=uuid4(),
            project=project,
            at=self._clock.now(),
            actor=actor.name if actor else "system",
            auth_channel=actor.channel if actor else "system",
            action=action,
            subject_kind=kind,
            subject_id=subject,
            decision=decision,
            code=_code(code),
            references=references or {},
        )

    async def _deny(
        self,
        project: UUID,
        actor: Actor,
        action: str,
        kind: SubjectKind,
        subject: UUID | None,
        error: ExternalError,
    ) -> None:
        try:
            await self._db(
                self._store.append_audit,
                self._event(project, actor, action, kind, subject, "denied", error.code),
            )
        except Exception:  # noqa: BLE001 - a denial audit failure never masks the denial
            return

    async def _idempotent(
        self,
        project: UUID,
        request_id: UUID,
        operation: str,
        content: object,
        compute: Callable[[], Awaitable[Json]],
    ) -> Json:
        """One stored result per (project, request ID, operation); a reused request ID with
        different content is refused."""
        content_hash = review_digest(content, domain="review-request.v1")
        stored = await self._db(self._store.stored_response, project, request_id, operation)
        if stored is not None:
            if stored.content_hash != content_hash:
                raise review_error("revision_conflict", "REVIEW_REQUEST_ID_REUSED")
            return stored.response
        response = await compute()
        saved = await self._db(
            self._store.store_response,
            project,
            StoredResponse(
                request_id=request_id,
                operation=operation,
                content_hash=content_hash,
                response=response,
            ),
        )
        if saved.content_hash != content_hash:
            raise review_error("revision_conflict", "REVIEW_REQUEST_ID_REUSED")
        return saved.response

    @staticmethod
    def _terminal(actor: Actor) -> None:
        if not actor.terminal:
            raise review_error("terminal_auth_required", "REVIEW_TERMINAL_AUTH_REQUIRED")

    # ================================================================== reviews

    async def create_review(
        self,
        project: UUID,
        actor: Actor,
        request_id: UUID,
        origin: Origin,
        *,
        series: str | None = None,
        matcher_mode: MatcherMode | None = None,
        cursor: str | None = None,
        model_pass: bool = False,
        limits: ReviewLimits | None = None,
    ) -> Json:
        self._enabled()
        mode = matcher_mode or self._settings.matcher_mode
        bounded = limits or self._settings.limits
        content = {
            "origin": origin.model_dump(mode="json"),
            "series": series,
            "mode": mode,
            "cursor": cursor,
            "model_pass": model_pass,
            "limits": bounded.model_dump(mode="json"),
        }

        async def compute() -> Json:
            try:
                pr = await self._pull_request_input(project, origin)
                analysis = await asyncio.to_thread(
                    self._analyze, project, origin, pr, mode, bounded, cursor
                )
                drafts = list(analysis.report.drafts)
                model_state: Literal["off", "not_configured", "validated"] = "off"
                if model_pass:
                    model_state = "not_configured"
                    if self._model is not None and analysis.engine is not None:
                        facts = analysis.engine.facts
                        context = screened_context(facts, drafts)
                        hypotheses = await self._model.hypothesize(context)
                        accepted, rejected = validate_hypotheses(facts, context, hypotheses)
                        drafts.extend(accepted)
                        if rejected:
                            analysis.gaps.append(f"MODEL_HYPOTHESES_REJECTED:{len(rejected)}")
                        model_state = "validated"
                run = await asyncio.to_thread(
                    self._settle_review,
                    project,
                    actor,
                    request_id,
                    origin,
                    series,
                    mode,
                    bounded,
                    analysis,
                    drafts,
                    model_state,
                )
            except ExternalError as error:
                await self._deny(project, actor, "review.create", "review", None, error)
                raise
            return self._run_view(run)

        return await self._idempotent(project, request_id, "review.create", content, compute)

    # ------------------------------------------------------------------ intake

    async def _pull_request_input(self, project: UUID, origin: Origin) -> _PullRequestInput | None:
        if not isinstance(origin, PullRequestOrigin):
            return None
        if not self._settings.external_enabled or self._pull_requests is None:
            raise review_error("disabled", "EXTERNAL_DISABLED")
        reads = self._pull_requests
        observation = await reads.pull_request(project, origin.pull_request)
        pages = [await reads.file_page(project, attempt) for attempt in origin.files]
        revision, resource = await reads.connection_revision(project, origin.connection)
        return _PullRequestInput(observation, pages, revision, resource)

    def _intake(
        self, project: UUID, origin: Origin, pr: _PullRequestInput | None, limits: ReviewLimits
    ) -> Intake:
        language = self._parser.language
        producers = {"parser": self._parser.producer}
        if isinstance(origin, SnapshotPairOrigin):
            base = self._snapshots.tree(project, origin.base, _TREE_ENTRIES)
            head = self._snapshots.tree(project, origin.head, _TREE_ENTRIES)
            return self._local(
                "snapshots",
                origin.model_dump(mode="json"),
                base,
                head,
                limits,
                "local",
                producers,
                lambda path, size: self._snapshots.read(project, origin.base, path, size),
                lambda path, size: self._snapshots.read(project, origin.head, path, size),
            )
        if isinstance(origin, BuildOrigin):
            if self._builds is None:
                raise review_error("unavailable", "REVIEW_BUILD_SOURCE_UNAVAILABLE")
            builds = self._builds
            base, head = builds.sealed(project, origin.run, origin.checkpoint)
            return self._local(
                "build",
                origin.model_dump(mode="json"),
                base,
                head,
                limits,
                "build",
                producers,
                lambda path, size: builds.read(project, origin.run, base.identifier, path, size),
                lambda path, size: builds.read(project, origin.run, origin.checkpoint, path, size),
            )
        if isinstance(origin, PatchOrigin):
            return self._patch(project, origin, limits, producers)
        assert pr is not None
        return self._pull_request(project, origin, pr, limits, producers, language)

    def _local(
        self,
        kind: str,
        payload: Json,
        base: SideTree,
        head: SideTree,
        limits: ReviewLimits,
        source: Literal["local", "patch", "build"],
        producers: Mapping[str, str],
        base_reader: Callable[[str, int], SourceBytes],
        head_reader: Callable[[str, int], SourceBytes],
    ) -> Intake:
        rows, renames, capped = local_manifest(
            base, head, language=self._parser.language, limits=limits, source=source
        )
        complete = base.complete and head.complete and not capped
        manifest: ManifestCompleteness = "complete" if complete else "partial"
        gaps = [*base.gaps, *head.gaps]
        if capped:
            gaps.append("REVIEW_MANIFEST_ROW_CAP")
        if not base.complete or not head.complete:
            gaps.append("LOCAL_INVENTORY_INCOMPLETE")
        comparison = freeze(
            kind,
            payload,
            side_ref(base),
            side_ref(head),
            manifest=manifest,
            pull_request=None,
            producers=producers,
            gaps=gaps,
        )
        return Intake(
            comparison,
            rows,
            base,
            head,
            renames,
            base_reader,
            head_reader,
            unknown_paths=not complete,
        )

    def _patch(
        self, project: UUID, origin: PatchOrigin, limits: ReviewLimits, producers: Mapping[str, str]
    ) -> Intake:
        """The unchanged Stage 16 authority parses and applies the patch (eight files, 256 KiB,
        same-path hunks). A larger or structural change needs a pair of inventories."""
        base = self._snapshots.tree(project, origin.base, _TREE_ENTRIES)
        try:
            screen_content(origin.patch)
            files = parse_patch(origin.patch)
        except ContentRejectedError:
            raise review_error("denial", "REVIEW_PATCH_SENSITIVE_CONTENT") from None
        except PatchRejected as error:
            raise review_error("invalid", "REVIEW_" + error.code) from None
        if not files or len(files) > MAX_PATCH_REVIEW_FILES:
            raise review_error("invalid", "REVIEW_PATCH_FILE_LIMIT")
        overlay: dict[str, bytes] = {}
        entries = dict(base.entries)
        for item in files:
            entry = base.entries.get(item.locator)
            if entry is None or entry.fingerprint is None or entry.excluded:
                raise review_error("invalid", "REVIEW_PATCH_BASELINE_UNAVAILABLE")
            raw = self._snapshots.read(project, origin.base, item.locator, MAX_SOURCE_BYTES)
            try:
                value = apply_patch(item, raw.data, entry.fingerprint)
            except PatchRejected as error:
                raise review_error("invalid", "REVIEW_" + error.code) from None
            if len(value) > MAX_SOURCE_BYTES:
                raise review_error("invalid", "REVIEW_PATCH_POSTIMAGE_LIMIT")
            overlay[item.locator] = value
            entries[item.locator] = TreeEntry(
                path=item.locator,
                fingerprint=hashlib.sha256(value).hexdigest(),
                mode=entry.mode,
                size=len(value),
                content="text",
            )
        patch_digest = hashlib.sha256(origin.patch.encode()).hexdigest()
        head = SideTree(
            authority="patch_overlay",
            identifier="patch:" + review_digest([base.identifier, patch_digest])[:32],
            entries=entries,
            complete=base.complete,
            gaps=base.gaps,
        )

        def head_reader(path: str, size: int) -> SourceBytes:
            data = overlay.get(path)
            if data is None:
                return self._snapshots.read(project, origin.base, path, size)
            if len(data) > size:
                raise review_error("exhausted_budget", "REVIEW_SOURCE_TOO_LARGE")
            return SourceBytes(data, hashlib.sha256(data).hexdigest())

        payload = {"kind": "patch", "base": str(origin.base), "patch_digest": patch_digest}
        return self._local(
            "patch",
            payload,
            base,
            head,
            limits,
            "patch",
            producers,
            lambda path, size: self._snapshots.read(project, origin.base, path, size),
            head_reader,
        )

    def _pull_request(
        self,
        project: UUID,
        origin: PullRequestOrigin,
        pr: _PullRequestInput,
        limits: ReviewLimits,
        producers: Mapping[str, str],
        language: Callable[[str], str | None],
    ) -> Intake:
        """Provider lists guide selection only. A side becomes authoritative only through a
        clean admitted snapshot recording the exact observed commit."""
        ancestor: str | None = None
        local = origin.head_snapshot or origin.base_snapshot
        if self._merge_bases is not None and local is not None:
            ancestor = self._merge_bases.merge_base(
                project, local, pr.observation.base_tip, pr.observation.head_commit
            )
        binding = pull_request_binding(
            pr.observation,
            pr.pages,
            origin.connection,
            origin.pull_number,
            pr.resource,
            producers["parser"],
            ancestor,
        )
        remote, blobs = remote_rows(pr.pages, language)
        base = (
            self._snapshots.tree(project, origin.base_snapshot, _TREE_ENTRIES)
            if origin.base_snapshot
            else None
        )
        head = (
            self._snapshots.tree(project, origin.head_snapshot, _TREE_ENTRIES)
            if origin.head_snapshot
            else None
        )
        # The branch started from the merge base. The tip is the only alternative, and a review
        # against it never claims an introduction.
        expected = (
            binding.merge_base
            if binding.merge_base is not None
            and base is not None
            and base.commit == binding.merge_base
            else binding.base_tip
        )
        base_ok, base_gaps = reconcile_side(base, expected, "BASE")
        head_ok, head_gaps = reconcile_side(head, binding.head_commit, "HEAD")
        gaps = [*binding.gaps, *base_gaps, *head_gaps]
        renames: dict[str, str] = {}
        base_reader: Callable[[str, int], SourceBytes] | None = None
        head_reader: Callable[[str, int], SourceBytes] | None = None
        if base_ok and head_ok and base is not None and head is not None:
            rows, renames, capped = local_manifest(
                base, head, language=language, limits=limits, source="local"
            )
            rows = reconcile_provider(rows, remote)
            if capped:
                gaps.append("REVIEW_MANIFEST_ROW_CAP")
            base_ref, head_ref = side_ref(base), side_ref(head)
            assert origin.base_snapshot is not None and origin.head_snapshot is not None
            base_reader = self._snapshot_reader(project, origin.base_snapshot)
            head_reader = self._snapshot_reader(project, origin.head_snapshot)
            local_complete = base.complete and head.complete and not capped
        elif head_ok and head is not None:
            gaps.append("BASELINE_REMOTE_ONLY")
            rows = []
            for row in remote:
                entry = head.entries.get(row.path)
                usable = (
                    row.change != "removed"
                    and entry is not None
                    and entry.fingerprint
                    and row.status == row.change
                    and row.language is not None
                    and (entry.size or 0) <= limits.file_bytes
                )
                rows.append(
                    row.model_copy(
                        update={
                            "eligibility": "eligible",
                            "proof_coverage": "unassessed",
                            "after_fingerprint": entry.fingerprint,
                            "source": "local",
                            "gap_reason": "BASELINE_REMOTE_ONLY",
                        }
                    )
                    if usable and entry is not None
                    else row
                )
            base_ref = side_ref(
                None, authority="remote_observation", commit=binding.base_tip, gaps=base_gaps
            )
            head_ref = side_ref(head)
            assert origin.head_snapshot is not None
            head_reader = self._snapshot_reader(project, origin.head_snapshot)
            local_complete = False
        else:
            rows = remote
            base_ref = side_ref(
                None, authority="remote_observation", commit=binding.base_tip, gaps=base_gaps
            )
            head_ref = side_ref(
                None, authority="remote_observation", commit=binding.head_commit, gaps=head_gaps
            )
            local_complete = False
        listed_complete = (
            not binding.truncated
            and binding.observed_total is not None
            and binding.listed == binding.observed_total
        )
        manifest: ManifestCompleteness = (
            "truncated"
            if binding.truncated
            else "complete"
            if listed_complete and (local_complete or not (base_ok and head_ok))
            else "partial"
        )
        payload = origin.model_dump(mode="json") | {
            "binding": binding.model_dump(mode="json"),
            "connection_revision": pr.connection_revision,
        }
        comparison = freeze(
            "github_pr",
            payload,
            base_ref,
            head_ref,
            manifest=manifest,
            pull_request=binding,
            producers={**producers, "github": binding.producer},
            gaps=gaps,
        )
        return Intake(
            comparison,
            rows,
            base if base_ok else None,
            head if head_ok else None,
            renames,
            base_reader,
            head_reader,
            provider_blobs=blobs,
            unknown_paths=binding.truncated or binding.observed_total is None,
            observed_total=binding.observed_total,
        )

    def _snapshot_reader(self, project: UUID, snapshot: UUID) -> Callable[[str, int], SourceBytes]:
        def read(path: str, size: int) -> SourceBytes:
            return self._snapshots.read(project, snapshot, path, size)

        return read

    # ------------------------------------------------------------------ analysis

    def _read(
        self,
        reader: Callable[[str, int], SourceBytes],
        path: str,
        expected: str | None,
        limits: ReviewLimits,
        analysis: _Analysis,
    ) -> bytes:
        usage = analysis.usage
        if usage.bytes_read >= limits.evidence_bytes:
            analysis.caps.add("REVIEW_EVIDENCE_BYTES_CAP")
            raise review_error("exhausted_budget", "REVIEW_EVIDENCE_BYTES_CAP")
        result = reader(path, limits.file_bytes)
        data = result.data
        if hashlib.sha256(data).hexdigest() != result.fingerprint or (
            expected is not None
            and not expected.startswith("git:")
            and expected != result.fingerprint
        ):
            raise review_error("stale_authority", "REVIEW_SOURCE_FINGERPRINT_MISMATCH")
        analysis.usage = usage.model_copy(
            update={
                "bytes_read": usage.bytes_read + len(data),
                "evidence_bytes": usage.evidence_bytes + len(data),
            }
        )
        return data

    def _analyze(
        self,
        project: UUID,
        origin: Origin,
        pr: _PullRequestInput | None,
        mode: MatcherMode,
        limits: ReviewLimits,
        cursor: str | None,
    ) -> _Analysis:
        intake = self._intake(project, origin, pr, limits)
        comparison = intake.comparison
        offset = 0
        if cursor is not None:
            bound, offset = decode_cursor(cursor)
            if bound != comparison.digest:
                raise review_error("stale_authority", "REVIEW_CURSOR_STALE")
        rows = list(intake.rows)
        chosen, following = select_slice(rows, offset, limits.source_files)
        analysis = _Analysis(intake=intake, rows=rows, offset=offset, following=following)
        analysis.rule_set = self._rules.current(project)
        if comparison.metadata_only or intake.head_reader is None:
            analysis.report.evaluated = {
                ident: "NOT_EVALUATED_METADATA_ONLY" for ident in sorted(RULES)
            }
            return analysis
        self._parse_slice(analysis, chosen, limits)
        self._parse_context(analysis, mode, limits)
        changed = {row.path for row in rows} | {
            row.previous_path for row in rows if row.previous_path
        }
        notes: tuple[DecisionNote, ...] = ()
        if self._execution is not None:
            analysis.paired = tuple(self._execution.paired_checks(project, comparison, origin))
        if self._memory is not None:
            notes = tuple(self._memory.notes(project, sorted(changed)[:64], self._clock.now()))
        eligible = sum(1 for row in rows if row.eligibility == "eligible")
        found = analysis.search
        given = EngineInput(
            project=str(project),
            comparison=comparison,
            rows=analysis.rows,
            base=analysis.base_files,
            head=analysis.head_files,
            renames=intake.renames,
            mode=mode,
            limits=limits,
            rule_set=analysis.rule_set,
            paired=analysis.paired,
            notes=notes,
            base_paths=frozenset(intake.base.entries) if intake.base else frozenset(),
            head_paths=frozenset(intake.head.entries) if intake.head else frozenset(),
            base_configs=module_configs(intake.base, intake.base_reader),
            head_configs=module_configs(intake.head, intake.head_reader),
            analyzed=analysis.analyzed,
            whole=offset == 0 and analysis.following is None and len(analysis.analyzed) == eligible,
            callers_searched=found.complete,
            unread=self._unread(analysis),
            caps=frozenset(analysis.caps),
        )
        result = analyze(given)
        extra = [
            path for path in sorted(result.wanted) if self._read_context(analysis, path, limits)
        ]
        if extra:
            result = analyze(replace(given, unread=self._unread(analysis)))
        analysis.engine = result
        analysis.report = result.report
        analysis.caps |= result.caps
        analysis.usage = analysis.usage.model_copy(
            update={
                "comparisons": result.matches.comparisons,
                "graph_nodes": result.nodes,
                "graph_edges": result.edges,
            }
        )
        return analysis

    @staticmethod
    def _unread(analysis: _Analysis) -> list[str]:
        """Files that may use a changed contract and that this review did not analyze."""
        found = analysis.search
        missed = [
            path
            for path in found.callers
            if path not in analysis.head_files or analysis.head_files[path].status != "parsed"
        ]
        unread = [f"head:unread_mention:{path}"[:300] for path in [*missed, *found.opaque][:64]]
        if not found.complete:
            unread.append("head:caller_search_incomplete")
        return unread

    def _parse_slice(
        self, analysis: _Analysis, chosen: Sequence[PathRow], limits: ReviewLimits
    ) -> None:
        intake = analysis.intake
        updated: dict[int, PathRow] = {}
        for index, row in enumerate(chosen):
            if "REVIEW_EVIDENCE_BYTES_CAP" in analysis.caps:
                analysis.following = analysis.offset + index
                break
            statuses: list[str] = []
            gap: str | None = None
            try:
                if row.change != "added" and intake.base_reader is not None:
                    source = row.previous_path or row.path
                    data = self._read(
                        intake.base_reader, source, row.before_fingerprint, limits, analysis
                    )
                    facts = self._parser.parse("base", source, data, row.before_mode)
                    analysis.base_files[source] = facts
                    statuses.append(facts.status)
                if row.change != "removed" and intake.head_reader is not None:
                    data = self._read(
                        intake.head_reader, row.path, row.after_fingerprint, limits, analysis
                    )
                    blob = intake.provider_blobs.get(row.path)
                    if blob is not None and git_blob_sha(data) != blob:
                        gap = "PROVIDER_BLOB_MISMATCH"
                        analysis.gaps.append(f"PROVIDER_BLOB_MISMATCH:{row.path}"[:200])
                    facts = self._parser.parse("head", row.path, data, row.after_mode)
                    analysis.head_files[row.path] = facts
                    statuses.append(facts.status)
            except ExternalError as error:
                if error.code == "REVIEW_EVIDENCE_BYTES_CAP":
                    analysis.following = analysis.offset + index
                    break
                gap = error.code[:80]
                statuses.append("failed")
            analysis.usage = analysis.usage.model_copy(
                update={"files_parsed": analysis.usage.files_parsed + len(statuses)}
            )
            if not statuses:
                parse_status = "not_attempted"
            elif "failed" in statuses:
                parse_status = "failed"
            elif "unsupported" in statuses:
                parse_status = "unsupported"
            elif "partial" in statuses:
                parse_status = "partial"
            else:
                parse_status = "parsed"
            coverage = {"parsed": "analyzed", "partial": "partial"}.get(parse_status, "unassessed")
            if coverage == "analyzed" and gap is None:
                analysis.analyzed.append(row.path)
            elif coverage == "analyzed":
                coverage = "partial"
            updated[row.ordinal] = row.model_copy(
                update={
                    "parse_status": parse_status,
                    "proof_coverage": coverage,
                    "gap_reason": gap or row.gap_reason if coverage != "analyzed" else None,
                }
            )
        analysis.rows = [updated.get(row.ordinal, row) for row in analysis.rows]

    def _parse_context(self, analysis: _Analysis, mode: MatcherMode, limits: ReviewLimits) -> None:
        """Read the unchanged files that mention what changed, those that may break first."""
        intake = analysis.intake
        reader = intake.head_reader
        if intake.head is None or reader is None:
            return
        matches = match(
            analysis.base_files,
            analysis.head_files,
            mode=mode,
            renames=intake.renames,
            candidate_limit=limits.candidates,
            comparison_limit=limits.comparisons,
        )
        change = changes(analysis.base_files, analysis.head_files, matches, intake.renames)
        entries = intake.head.entries

        def scan(path: str) -> bytes:
            source = reader(path, limits.file_bytes)
            if (
                source.fingerprint != entries[path].fingerprint
                or hashlib.sha256(source.data).hexdigest() != source.fingerprint
            ):
                raise review_error("stale_authority", "REVIEW_SOURCE_FINGERPRINT_MISMATCH")
            return source.data

        analysis.search = found = search(
            intake.head,
            scan,
            change,
            set(analysis.head_files),
            self._parser.language,
            self._mentions,
            limits,
        )
        analysis.usage = analysis.usage.model_copy(
            update={"scanned_files": found.files, "scanned_bytes": found.bytes}
        )
        for path in (*found.callers, *found.related):
            if not self._read_context(analysis, path, limits):
                break

    def _read_context(self, analysis: _Analysis, path: str, limits: ReviewLimits) -> bool:
        """Parse one unchanged file for both sides from the same verified bytes, so that its
        declarations pair as ``unchanged``. ``False`` when the budget is spent."""
        intake = analysis.intake
        head, reader = intake.head, intake.head_reader
        usage = analysis.usage
        if (
            head is None
            or reader is None
            or usage.context_files >= limits.context_files
            or "REVIEW_EVIDENCE_BYTES_CAP" in analysis.caps
        ):
            return False
        entry = head.entries.get(path)
        if entry is None or self._parser.language(path) is None:
            return True
        try:
            data = self._read(reader, path, entry.fingerprint, limits, analysis)
        except ExternalError:
            return True
        analysis.usage = analysis.usage.model_copy(
            update={"context_files": usage.context_files + 1}
        )
        analysis.head_files[path] = self._parser.parse("head", path, data, entry.mode)
        before = intake.base.entries.get(path) if intake.base is not None else None
        if before is not None and before.fingerprint == entry.fingerprint:
            analysis.base_files[path] = self._parser.parse("base", path, data, before.mode)
        return True

    # ------------------------------------------------------------------ settle

    def _settle_review(
        self,
        project: UUID,
        actor: Actor,
        request_id: UUID,
        origin: Origin,
        series: str | None,
        mode: MatcherMode,
        limits: ReviewLimits,
        analysis: _Analysis,
        drafts: list[FindingDraft],
        model_state: Literal["off", "not_configured", "validated"],
    ) -> ReviewRun:
        at = self._clock.now()
        review = uuid4()
        comparison = analysis.intake.comparison
        findings = build_findings(project, review, drafts, at)
        previous = self._store.latest_in_series(project, series) if series else None
        open_items = self._open_items(project, previous) if previous else []
        removed = {
            row.previous_path or row.path for row in analysis.rows if row.change == "removed"
        }
        findings, history = carry_history(
            review,
            findings,
            previous,
            open_items,
            analysis.report.evaluated,
            set(analysis.analyzed),
            removed,
            recheck=lambda item: _still_fails(item, analysis.engine),
            same_baseline=previous is not None
            and previous.comparison.base.tree_digest is not None
            and previous.comparison.base.tree_digest == comparison.base.tree_digest,
        )
        coverage = self._coverage(analysis, comparison)
        active = self._store.active_policy(project)
        exceptions = self._store.exceptions(project, active.id) if active else []
        recommendation = evaluate(
            findings,
            coverage,
            comparison,
            analysis.report.evaluated,
            active,
            exceptions,
            at,
            paired_evidence=has_paired_evidence(analysis.paired),
            enforcement=self._settings.enforcement,
            carried=still_open(history, open_items),
        )
        declarations = self._declarations(analysis)
        state: RunState = (
            "metadata_only"
            if comparison.metadata_only
            else "completed"
            if coverage.complete
            else "partial"
        )
        rule_set = analysis.rule_set
        counts = self._counts(analysis, findings, recommendation, declarations)
        run = ReviewRun(
            id=review,
            project=project,
            request_id=request_id,
            origin=comparison.origin,
            series=series,
            previous_review=previous.id if previous else None,
            comparison=comparison,
            state=state,
            matcher_mode=mode,
            limits=limits,
            usage=analysis.usage,
            coverage=coverage,
            impact=analysis.impact,
            recommendation=recommendation,
            counts=counts,
            cache_key=review_digest(
                {
                    "comparison": comparison.digest,
                    "offset": analysis.offset,
                    "mode": mode,
                    "limits": limits.model_dump(mode="json"),
                    "parser": self._parser.producer,
                    "rules": rule_set.digest if rule_set else None,
                    "policy": active.digest if active else None,
                    "model_pass": model_state,
                    "enforcement": self._settings.enforcement,
                },
                domain="review-cache.v1",
            ),
            model_pass=model_state,
            rule_set={
                "version": rule_set.version,
                "digest": rule_set.digest,
                "contract": rule_set.contract,
            }
            if rule_set
            else {},
            evaluated=dict(analysis.report.evaluated),
            paired_evidence=has_paired_evidence(analysis.paired),
            analyzed_paths=tuple(analysis.analyzed[:128]),
            gaps=tuple(dict.fromkeys(analysis.gaps))[:128],
            created_at=at,
        )
        audit = self._event(
            project,
            actor,
            "review.create",
            "review",
            review,
            "recorded",
            "REVIEW_RECORDED",
            {
                "comparison_digest": comparison.digest,
                "origin": comparison.origin,
                "state": state,
                "outcome": recommendation.outcome,
                "findings": len(findings),
                "paths": len(analysis.rows),
                "policy_digest": active.digest if active else None,
            },
        )
        return self._store.insert_review(
            run,
            analysis.rows,
            declarations,
            analysis.matches.matches,
            findings,
            history,
            audit,
        )

    def _open_items(self, project: UUID, previous: ReviewRun) -> list[Finding]:
        """What the series still has open: the previous findings and the older ones it carried."""
        found = {item.id: item for item in self._store.findings(project, previous.id)}
        carried = [
            entry.previous_finding
            for entry in self._store.history(project, previous.id)
            if entry.finding is None and entry.state != "resolved" and entry.previous_finding
        ]
        if len(carried) > _MAX_CARRIED:
            raise review_error("exhausted_budget", "REVIEW_SERIES_HISTORY_CAP")
        for ident in carried:
            if ident not in found:
                found[ident] = self._store.finding(project, ident)
        return list(found.values())

    @staticmethod
    def _coverage(analysis: _Analysis, comparison: FrozenComparison) -> Coverage:
        intake = analysis.intake
        following = analysis.following
        if analysis.engine is None:
            return Coverage(
                manifest=comparison.manifest,
                listed_paths=len(analysis.rows),
                observed_total=intake.observed_total,
                unknown_paths=intake.unknown_paths or comparison.manifest != "complete",
                eligible=sum(1 for row in analysis.rows if row.eligibility == "eligible"),
                analyzed=0,
                semantic_ratio=0.0,
                impact="none",
                impact_frontier=0,
                execution="none",
                slice_offset=analysis.offset,
            )
        return coverage_of(
            analysis.engine,
            observed_total=intake.observed_total,
            unknown_paths=intake.unknown_paths,
            slice_offset=analysis.offset,
            continuation=encode_cursor(comparison.digest, following)
            if following is not None
            else None,
        )

    @staticmethod
    def _declarations(analysis: _Analysis) -> list[Declaration]:
        seen: dict[tuple[str, str], Declaration] = {}
        for files in (analysis.base_files, analysis.head_files):
            for facts in files.values():
                for item in facts.declarations:
                    seen.setdefault((item.side, item.key), item)
                    if len(seen) >= _MAX_DECLARATIONS:
                        return list(seen.values())
        return list(seen.values())

    @staticmethod
    def _counts(
        analysis: _Analysis,
        findings: Sequence[Finding],
        recommendation: Recommendation,
        declarations: Sequence[Declaration],
    ) -> dict[str, int]:
        counts: Counter[str] = Counter()
        counts["paths"] = len(analysis.rows)
        counts["eligible"] = sum(1 for row in analysis.rows if row.eligibility == "eligible")
        counts["analyzed"] = len(analysis.analyzed)
        counts["declarations"] = len(declarations)
        counts["matches"] = len(analysis.matches.matches)
        counts["findings"] = len(findings)
        for item in findings:
            counts["class:" + item.evidence_class] += 1
        for decision in recommendation.decisions:
            counts["disposition:" + decision.disposition] += 1
        for kind in analysis.matches.kinds.values():
            counts["match:" + kind] += 1
        return dict(counts)

    # ------------------------------------------------------------------ views

    @staticmethod
    def _run_view(run: ReviewRun) -> Json:
        data: Json = run.model_dump(mode="json")
        return data

    async def review(self, project: UUID, review: UUID) -> Json:
        self._enabled()
        run = await self._db(self._store.review, project, review)
        history = await self._db(self._store.history, project, review)
        publications = await self._db(self._store.publications, project, review)
        return self._run_view(run) | {
            "history": [item.model_dump(mode="json") for item in history],
            "publications": [self._publication_view(item) for item in publications],
        }

    async def reviews(self, project: UUID, cursor: str | None, limit: int) -> Page:
        self._enabled()
        return await self._db(self._store.reviews, project, cursor, limit)

    async def paths(
        self, project: UUID, review: UUID, after: int, limit: int, status: str | None
    ) -> Json:
        self._enabled()
        await self._db(self._store.review, project, review)
        rows = await self._db(self._store.paths, project, review, after, limit, status)
        return {
            "items": [row.model_dump(mode="json") for row in rows],
            "after": rows[-1].ordinal if len(rows) >= limit else None,
        }

    async def declarations(
        self, project: UUID, review: UUID, after: str, limit: int, side: str | None
    ) -> Json:
        self._enabled()
        await self._db(self._store.review, project, review)
        rows = await self._db(self._store.declarations, project, review, after, limit, side)
        return {
            "items": [row.model_dump(mode="json") for row in rows],
            "after": rows[-1].key if len(rows) >= limit else None,
        }

    async def matches(
        self, project: UUID, review: UUID, after: int, limit: int, kind: str | None
    ) -> Json:
        self._enabled()
        await self._db(self._store.review, project, review)
        rows = await self._db(self._store.matches, project, review, after, limit, kind)
        return {
            "items": [row.model_dump(mode="json") for row in rows],
            "after": rows[-1].ordinal if len(rows) >= limit else None,
            "note": "Scores are ranking heuristics, never probabilities or proof of equivalence.",
        }

    async def findings(self, project: UUID, review: UUID, include_unsupported: bool) -> Json:
        self._enabled()
        run = await self._db(self._store.review, project, review)
        items = await self._db(self._store.findings, project, review)
        decisions = {item.finding: item for item in run.recommendation.decisions}
        rows: list[Json] = []
        for item in items:
            if item.evidence_class == "unsupported" and not include_unsupported:
                continue
            decision = decisions.get(item.id)
            rows.append(
                item.model_dump(mode="json")
                | {
                    "decision": decision.model_dump(mode="json") if decision else None,
                }
            )
        return {"items": rows, "recommendation": run.recommendation.model_dump(mode="json")}

    async def finding(self, project: UUID, finding: UUID) -> Json:
        self._enabled()
        item = await self._db(self._store.finding, project, finding)
        run = await self._db(self._store.review, project, item.review)
        decision = next(
            (entry for entry in run.recommendation.decisions if entry.finding == item.id), None
        )
        occurrences = await self._db(self._store.cause_history, project, item.cause_fingerprint, 20)
        data: Json = item.model_dump(mode="json")
        return data | {
            "decision": decision.model_dump(mode="json") if decision else None,
            "occurrences": [
                {
                    "finding": str(entry.id),
                    "review": str(entry.review),
                    "evidence_class": entry.evidence_class,
                    "history": entry.history,
                    "created_at": entry.created_at.isoformat(),
                }
                for entry in occurrences
            ],
        }

    async def audit(self, project: UUID, cursor: str | None, limit: int) -> Page:
        self._enabled()
        return await self._db(self._store.list_audit, project, cursor, limit)

    # ================================================================== policies

    async def propose_policy(
        self,
        project: UUID,
        actor: Actor,
        request_id: UUID,
        body: Json,
        effective_at: datetime | None,
    ) -> Json:
        """Propose an immutable ``review-policy.v1`` revision. Unknown rules, inconsistent
        thresholds and attempts to bypass proof or approval are rejected."""
        self._enabled()
        content = {
            "body": body,
            "effective_at": effective_at.isoformat() if effective_at else None,
            "session": actor.session_digest,
        }

        async def compute() -> Json:
            try:
                parsed = parse_policy(body)
                at = self._clock.now()
                effective = effective_at or at
                revision = await self._db(self._store.next_policy_revision, project)
                policy = ReviewPolicy(
                    id=uuid4(),
                    project=project,
                    revision=revision,
                    author=actor.name,
                    auth_channel=actor.channel
                    if actor.channel in {"terminal", "paired_browser"}
                    else "terminal",
                    effective_at=effective,
                    body=parsed,
                    digest=policy_digest(project, revision, actor.name, effective, parsed),
                    created_at=at,
                )
                audit = self._event(
                    project,
                    actor,
                    "policy.propose",
                    "policy",
                    policy.id,
                    "recorded",
                    "REVIEW_POLICY_PROPOSED",
                    {"revision": revision, "digest": policy.digest},
                )
                stored = await self._db(self._store.insert_policy, policy, audit)
            except ExternalError as error:
                await self._deny(project, actor, "policy.propose", "policy", None, error)
                raise
            return self._policy_view(stored)

        return await self._idempotent(project, request_id, "policy.propose", content, compute)

    @staticmethod
    def _policy_view(policy: ReviewPolicy) -> Json:
        data: Json = policy.model_dump(mode="json")
        return data

    async def policy(self, project: UUID, policy: UUID) -> Json:
        self._enabled()
        return self._policy_view(await self._db(self._store.policy, project, policy))

    async def policies(self, project: UUID, cursor: str | None, limit: int) -> Page:
        self._enabled()
        return await self._db(self._store.policies, project, cursor, limit)

    async def active_policy(self, project: UUID) -> Json:
        self._enabled()
        active = await self._db(self._store.active_policy, project)
        return {"active": self._policy_view(active) if active else None}

    async def preview_policy(self, project: UUID, policy: UUID, limit: int) -> Json:
        """Dry run on retained reviews. Historical verdicts are never modified."""
        self._enabled()
        candidate = await self._db(self._store.policy, project, policy)
        active = await self._db(self._store.active_policy, project)
        exceptions = (
            await self._db(self._store.exceptions, project, active.id if active else None)
            if active
            else []
        )
        runs = await self._db(
            self._store.recent_reviews, project, max(1, min(limit, _PREVIEW_EXAMPLES))
        )
        examples = [(run, await self._db(self._store.findings, project, run.id)) for run in runs]
        rows = preview(
            candidate.body,
            examples,
            active,
            exceptions,
            self._clock.now(),
            self._settings.enforcement,
        )
        return {
            "policy": str(candidate.id),
            "revision": candidate.revision,
            "digest": candidate.digest,
            "state": candidate.state,
            "active": str(active.id) if active else None,
            "examples": rows,
            "note": "Preview only. Historical verdicts are not modified.",
        }

    async def activate_policy(
        self,
        project: UUID,
        actor: Actor,
        policy: UUID,
        request_id: UUID,
        digest_value: str,
        expected_revision: int,
    ) -> Json:
        """Terminal-only activation of the exact displayed digest."""
        self._enabled()

        async def compute() -> Json:
            try:
                self._terminal(actor)
                current = await self._db(self._store.policy, project, policy)
                if current.digest != digest_value:
                    raise review_error("stale_authority", "REVIEW_POLICY_DIGEST_MISMATCH")
                at = self._clock.now()
                if current.effective_at > at:
                    raise review_error("invalid", "REVIEW_POLICY_NOT_YET_EFFECTIVE")
                audit = self._event(
                    project,
                    actor,
                    "policy.activate",
                    "policy",
                    policy,
                    "allowed",
                    "REVIEW_POLICY_ACTIVATED",
                    {"revision": current.revision, "digest": current.digest},
                )
                activated = await self._db(
                    self._store.activate_policy, project, policy, expected_revision, at, audit
                )
            except ExternalError as error:
                await self._deny(project, actor, "policy.activate", "policy", policy, error)
                raise
            return self._policy_view(activated)

        return await self._idempotent(
            project,
            request_id,
            "policy.activate",
            [str(policy), digest_value, expected_revision, actor.session_digest],
            compute,
        )

    # ================================================================== exceptions

    async def propose_exception(
        self,
        project: UUID,
        actor: Actor,
        request_id: UUID,
        finding: UUID,
        reason: str,
        expires_at: datetime,
    ) -> Json:
        """Propose a scoped exception for one cause under the active policy revision. It never
        overrides disclosure or safety constraints and never transfers across an uncertain
        match. Only the terminal operator can approve it."""
        self._enabled()
        content = {
            "finding": str(finding),
            "reason": reason,
            "expires_at": expires_at.isoformat(),
            "session": actor.session_digest,
        }

        async def compute() -> Json:
            try:
                item = await self._db(self._store.finding, project, finding)
                active = await self._db(self._store.active_policy, project)
                if active is None:
                    raise review_error("denial", "REVIEW_EXCEPTION_REQUIRES_ACTIVE_POLICY")
                rules = active.body.exception_rules
                spec = RULES[item.rule]
                if not rules.allowed or not spec.exceptable:
                    raise review_error("denial", "REVIEW_EXCEPTION_NOT_ALLOWED")
                if rules.families and item.family not in rules.families:
                    raise review_error("denial", "REVIEW_EXCEPTION_FAMILY_NOT_ALLOWED")
                if item.match_confidence == "heuristic":
                    raise review_error("denial", "REVIEW_EXCEPTION_UNCERTAIN_MATCH")
                if item.evidence_class == "unsupported":
                    raise review_error("invalid", "REVIEW_EXCEPTION_UNSUPPORTED_FINDING")
                at = self._clock.now()
                expires = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=UTC)
                if expires <= at or expires > at + timedelta(days=rules.max_days):
                    raise review_error("invalid", "REVIEW_EXCEPTION_EXPIRY_INVALID")
                exception = ReviewException(
                    id=uuid4(),
                    project=project,
                    owner=actor.name,
                    reason=reason,
                    cause_fingerprint=item.cause_fingerprint,
                    rule=item.rule,
                    policy=active.id,
                    policy_revision=active.revision,
                    expires_at=expires,
                    digest=exception_digest(
                        project,
                        actor.name,
                        reason,
                        item.cause_fingerprint,
                        item.rule,
                        active.id,
                        active.revision,
                        expires,
                    ),
                    created_at=at,
                )
                audit = self._event(
                    project,
                    actor,
                    "exception.propose",
                    "exception",
                    exception.id,
                    "recorded",
                    "REVIEW_EXCEPTION_PROPOSED",
                    {
                        "digest": exception.digest,
                        "policy_revision": active.revision,
                        "cause_fingerprint": item.cause_fingerprint,
                    },
                )
                stored = await self._db(self._store.insert_exception, exception, audit)
            except ExternalError as error:
                await self._deny(project, actor, "exception.propose", "exception", None, error)
                raise
            view: Json = stored.model_dump(mode="json")
            return view

        return await self._idempotent(project, request_id, "exception.propose", content, compute)

    async def exceptions(self, project: UUID, policy: UUID | None) -> Json:
        self._enabled()
        items = await self._db(self._store.exceptions, project, policy)
        at = self._clock.now()
        return {
            "items": [
                item.model_dump(mode="json") | {"in_force": item.active_at(at)} for item in items
            ]
        }

    async def activate_exception(
        self,
        project: UUID,
        actor: Actor,
        exception: UUID,
        request_id: UUID,
        digest_value: str,
        expected_revision: int,
    ) -> Json:
        """Terminal-only approval for the exact displayed digest, under the still-active policy
        revision it names."""
        self._enabled()

        async def compute() -> Json:
            try:
                self._terminal(actor)
                current = await self._db(self._store.exception, project, exception)
                if current.digest != digest_value:
                    raise review_error("stale_authority", "REVIEW_EXCEPTION_DIGEST_MISMATCH")
                active = await self._db(self._store.active_policy, project)
                if (
                    active is None
                    or active.id != current.policy
                    or (active.revision != current.policy_revision)
                ):
                    raise review_error("stale_authority", "REVIEW_EXCEPTION_POLICY_CHANGED")
                audit = self._event(
                    project,
                    actor,
                    "exception.activate",
                    "exception",
                    exception,
                    "allowed",
                    "REVIEW_EXCEPTION_ACTIVATED",
                    {"digest": current.digest, "policy_revision": current.policy_revision},
                )
                activated = await self._db(
                    self._store.activate_exception,
                    project,
                    exception,
                    expected_revision,
                    self._clock.now(),
                    audit,
                )
            except ExternalError as error:
                await self._deny(
                    project, actor, "exception.activate", "exception", exception, error
                )
                raise
            view: Json = activated.model_dump(mode="json")
            return view

        return await self._idempotent(
            project,
            request_id,
            "exception.activate",
            [str(exception), digest_value, expected_revision, actor.session_digest],
            compute,
        )

    # ================================================================== publication

    def _publishing(self) -> PullRequestReads:
        if (
            not self._settings.publication_enabled
            or not self._settings.external_enabled
            or (self._pull_requests is None)
        ):
            raise review_error("disabled", "REVIEW_PUBLICATION_DISABLED")
        return self._pull_requests

    @staticmethod
    def _publication_view(item: Publication) -> Json:
        data: Json = item.model_dump(mode="json", exclude={"body"})
        return data | {
            "current_head_clearance": "withheld"
            if item.state != "published"
            else ("withheld" if item.code else "not_claimed"),
        }

    async def preview_publication(
        self,
        project: UUID,
        actor: Actor,
        request_id: UUID,
        review: UUID,
        event: ReviewEvent | None,
        selected: Sequence[UUID] | None,
    ) -> Json:
        """Render selected admissible findings with explicit coverage limits, bind the fresh
        policy decision, repository, commit, event, coordinates and exact text, and create the
        Wave 1 external preview. Nothing is sent."""
        self._enabled()
        reads = self._publishing()
        content = {
            "review": str(review),
            "event": event,
            "findings": sorted(str(item) for item in selected) if selected else None,
            "session": actor.session_digest,
        }

        async def compute() -> Json:
            try:
                publication = await self._prepare_publication(
                    project, actor, request_id, review, event, selected, reads
                )
            except ExternalError as error:
                await self._deny(project, actor, "publication.preview", "publication", None, error)
                raise
            return self._publication_view(publication) | {"body": publication.body}

        return await self._idempotent(project, request_id, "publication.preview", content, compute)

    async def _prepare_publication(
        self,
        project: UUID,
        actor: Actor,
        request_id: UUID,
        review: UUID,
        event: ReviewEvent | None,
        selected: Sequence[UUID] | None,
        reads: PullRequestReads,
    ) -> Publication:
        run = await self._db(self._store.review, project, review)
        binding = run.comparison.pull_request
        if run.origin != "github_pr" or binding is None:
            raise review_error("invalid", "REVIEW_PUBLICATION_REQUIRES_PULL_REQUEST")
        if run.comparison.metadata_only and selected:
            raise review_error("invalid", "REVIEW_METADATA_ONLY_HAS_NO_FINDINGS")
        policy = await self._db(self._store.active_policy, project)
        if policy is None:
            raise review_error("denial", "REVIEW_PUBLICATION_REQUIRES_ACTIVE_POLICY")
        findings = await self._db(self._store.findings, project, review)
        exceptions = await self._db(self._store.exceptions, project, policy.id)
        at = self._clock.now()
        # A fresh decision under the current policy; the recorded verdict is unchanged.
        decision = evaluate(
            findings,
            run.coverage,
            run.comparison,
            run.evaluated,
            policy,
            exceptions,
            at,
            paired_evidence=run.paired_evidence,
            series_open="SERIES_ITEMS_STILL_OPEN" in run.recommendation.withheld,
            enforcement=self._settings.enforcement,
        )
        decisions = {item.finding: item for item in decision.decisions}
        admissible = [
            item
            for item in findings
            if item.evidence_class in PUBLISHABLE_CLASSES
            and decisions.get(item.id) is not None
            and decisions[item.id].disposition in _PUBLISHABLE_DISPOSITIONS
        ]
        if selected is not None:
            wanted = set(selected)
            allowed = {item.id for item in admissible}
            if not wanted <= allowed:
                raise review_error("invalid", "REVIEW_FINDING_NOT_PUBLISHABLE")
            chosen = [item for item in admissible if item.id in wanted]
        else:
            chosen = admissible
        blocking = any(decisions[item.id].disposition == "blocking" for item in chosen)
        chosen_event: ReviewEvent = event or ("REQUEST_CHANGES" if blocking else "COMMENT")
        if chosen_event == "APPROVE":
            raise review_error("unsupported_contract", "REVIEW_APPROVE_NOT_SUPPORTED")
        if chosen_event == "REQUEST_CHANGES" and self._settings.enforcement == "advisory":
            raise review_error("denial", "REVIEW_ADVISORY_MODE_NEVER_BLOCKS")
        if chosen_event == "REQUEST_CHANGES" and not blocking:
            raise review_error("invalid", "REVIEW_EVENT_NOT_SUPPORTED_BY_DECISION")
        revision, resource = await reads.connection_revision(project, binding.connection)
        if resource.lower() != binding.repository.lower():
            raise review_error("stale_authority", "REVIEW_REPOSITORY_CHANGED")
        rows = await self._db(self._store.paths, project, review, -1, 3000, None)
        by_path = {row.path: row for row in rows}
        inline = inline_coordinates(chosen, by_path)
        bound_run = run.model_copy(update={"recommendation": decision})
        body = render_body(bound_run, policy, binding.head_commit, chosen, decisions)
        body_digest = review_digest(body, domain="review-publication-body.v1")
        external = await reads.preview_review(
            project,
            actor,
            uuid5(NAMESPACE_URL, f"buildlens-review-publication:{request_id}"),
            binding.connection,
            revision,
            {
                "pull_number": binding.pull_number,
                "commit_id": binding.head_commit,
                "event": chosen_event,
                "body": body,
            },
            [f"review:{run.id}", f"policy:{policy.id}:{policy.revision}"],
        )
        try:
            external_id = UUID(str(external["id"]))
            external_digest = str(external["digest"])
        except (KeyError, ValueError):
            raise review_error("unavailable", "REVIEW_EXTERNAL_PREVIEW_MALFORMED") from None
        draft = Publication(
            id=uuid4(),
            project=project,
            request_id=request_id,
            review=run.id,
            policy=policy.id,
            policy_revision=policy.revision,
            policy_digest=policy.digest,
            connection=binding.connection,
            repository=binding.repository,
            pull_number=binding.pull_number,
            commit=binding.head_commit,
            event=chosen_event,
            findings=tuple(item.id for item in chosen),
            inline=tuple(inline),
            body=body,
            body_digest=body_digest,
            external_preview=external_id,
            external_preview_digest=external_digest,
            digest="0" * 64,
            created_at=at,
            updated_at=at,
        )
        publication = draft.model_copy(update={"digest": publication_digest(draft.binding())})
        audit = self._event(
            project,
            actor,
            "publication.preview",
            "publication",
            publication.id,
            "recorded",
            "REVIEW_PUBLICATION_PREVIEWED",
            {
                "digest": publication.digest,
                "event": chosen_event,
                "commit": binding.head_commit,
                "findings": len(chosen),
                "policy_revision": policy.revision,
                "body_digest": body_digest,
            },
        )
        return await self._db(self._store.insert_publication, publication, audit)

    async def publication(self, project: UUID, publication: UUID) -> Json:
        self._enabled()
        item = await self._db(self._store.publication, project, publication)
        return self._publication_view(item) | {"body": item.body}

    async def approve_publication(
        self,
        project: UUID,
        actor: Actor,
        publication: UUID,
        request_id: UUID,
        digest_value: str,
        expected_revision: int,
    ) -> Json:
        """Human approval of the exact previewed publication. Current policy authority is
        rechecked before sending; the approved commit is always passed and the post-send
        recheck of the pull request head classifies a concurrent push."""
        self._enabled()
        reads = self._publishing()

        async def compute() -> Json:
            try:
                item = await self._db(self._store.publication, project, publication)
                if item.digest != digest_value:
                    raise review_error("stale_authority", "REVIEW_PUBLICATION_DIGEST_MISMATCH")
                if item.revision != expected_revision or item.state != "previewed":
                    raise review_error("revision_conflict", "REVIEW_PUBLICATION_NOT_PREVIEWED")
                if item.event == "REQUEST_CHANGES" and self._settings.enforcement == "advisory":
                    raise review_error("denial", "REVIEW_ADVISORY_MODE_NEVER_BLOCKS")
                active = await self._db(self._store.active_policy, project)
                if (
                    active is None
                    or active.id != item.policy
                    or (
                        active.revision != item.policy_revision
                        or active.digest != item.policy_digest
                    )
                ):
                    settled = await self._transition(
                        project, actor, item, "invalidated", "REVIEW_POLICY_CHANGED"
                    )
                    return self._publication_view(settled)
                state, code, attempt, head = await self._send(
                    project, actor, item, reads, request_id
                )
                settled = await self._transition(
                    project, actor, item, state, code, attempt=attempt, head=head
                )
            except ExternalError as error:
                await self._deny(
                    project, actor, "publication.approve", "publication", publication, error
                )
                raise
            return self._publication_view(settled)

        return await self._idempotent(
            project,
            request_id,
            "publication.approve",
            [str(publication), digest_value, expected_revision, actor.session_digest],
            compute,
        )

    async def _send(
        self,
        project: UUID,
        actor: Actor,
        item: Publication,
        reads: PullRequestReads,
        request_id: UUID,
    ) -> tuple[PublicationState, str | None, UUID | None, str | None]:
        try:
            view = await reads.approve(
                project,
                actor,
                item.external_preview,
                item.external_preview_digest,
                uuid5(NAMESPACE_URL, f"buildlens-review-approval:{request_id}"),
            )
        except ExternalError as error:
            if error.kind == "delivery_unknown":
                return "delivery_unknown", "REVIEW_DELIVERY_UNKNOWN", error.attempt, None
            if "HEAD_MOVED" in error.code:
                return "invalidated", "REVIEW_HEAD_MOVED_BEFORE_SEND", error.attempt, None
            if error.kind in {"stale_authority", "revision_conflict"}:
                return "invalidated", _code(error.code), error.attempt, None
            raise
        return classify_attempt(view, item.commit)

    async def _transition(
        self,
        project: UUID,
        actor: Actor | None,
        item: Publication,
        state: PublicationState,
        code: str | None,
        *,
        attempt: UUID | None = None,
        head: str | None = None,
    ) -> Publication:
        updated = item.model_copy(
            update={
                "state": state,
                "code": code,
                "updated_at": self._clock.now(),
                "external_attempt": attempt or item.external_attempt,
                "observed_head": head if head is not None else item.observed_head,
                "revision": item.revision + 1,
            }
        )
        audit = self._event(
            project,
            actor,
            "publication." + state,
            "publication",
            item.id,
            "allowed" if state in {"published", "published_stale"} else "recorded",
            code or "REVIEW_PUBLICATION_" + state.upper(),
            {
                "digest": item.digest,
                "commit": item.commit,
                "state": state,
                "external_attempt": str(attempt) if attempt else None,
                "observed_head": head,
            },
        )
        return await self._db(self._store.update_publication, updated, item.revision, audit)

    async def reconcile_publication(
        self,
        project: UUID,
        actor: Actor,
        publication: UUID,
        request_id: UUID,
        expected_revision: int,
    ) -> Json:
        """Re-read the Wave 1 attempt of an uncertain publication. Attribution comes only from
        the attempt's own reconciliation (remote ID or a unique verifiable match); otherwise
        the publication stays unresolved."""
        self._enabled()
        reads = self._publishing()

        async def compute() -> Json:
            item = await self._db(self._store.publication, project, publication)
            if item.revision != expected_revision:
                raise review_error("revision_conflict", "REVIEW_PUBLICATION_REVISION_CHANGED")
            if item.state != "delivery_unknown" or item.external_attempt is None:
                return self._publication_view(item)
            view = await reads.attempt(project, item.external_attempt)
            state, code, _attempt, head = classify_attempt(view, item.commit)
            if state == item.state:
                return self._publication_view(item) | {"reconciliation": view.get("reconciliation")}
            settled = await self._transition(project, actor, item, state, code, head=head)
            return self._publication_view(settled)

        return await self._idempotent(
            project,
            request_id,
            "publication.reconcile",
            [str(publication), expected_revision],
            compute,
        )


def classify_attempt(
    view: Json, commit: str
) -> tuple[PublicationState, str | None, UUID | None, str | None]:
    """Map a Wave 1 attempt view to a publication state.

    * ``succeeded`` and the post-send recheck saw the approved head: ``published``;
    * ``succeeded`` but the head moved (or the review names another commit):
      ``published_stale`` - published against an older revision, never republished;
    * ``succeeded`` without a head recheck: ``published`` with current-head clearance withheld;
    * an unresolved or uncertain attempt: ``delivery_unknown`` until reconciliation attributes
      it; a confirmed non-delivery or a pre-send refusal: ``failed``.
    """
    raw = view.get("id")
    attempt = UUID(str(raw)) if isinstance(raw, str) else None
    state = view.get("state")
    observed = view.get("observed")
    observed = observed if isinstance(observed, dict) else {}
    reconciliation = view.get("reconciliation")
    status = reconciliation if isinstance(reconciliation, str) else None
    current = observed.get("current_head")
    head = current if isinstance(current, str) else None
    if state == "succeeded" or (state == "delivery_unknown" and status == "confirmed_delivered"):
        returned = observed.get("commit_id")
        postcondition = observed.get("postcondition")
        if postcondition == "REVIEW_RACE_HEAD_MOVED" or (
            isinstance(returned, str) and returned != commit
        ):
            return "published_stale", "REVIEW_PUBLISHED_AGAINST_OLDER_REVISION", attempt, head
        if postcondition == "HEAD_UNCHANGED" and state == "succeeded":
            return "published", None, attempt, commit
        return "published", "CURRENT_HEAD_UNCONFIRMED", attempt, head
    if state == "delivery_unknown" and status == "confirmed_not_delivered":
        return "failed", "REVIEW_CONFIRMED_NOT_DELIVERED", attempt, None
    if state in {"delivery_unknown", "admitted", "dispatching"} or view.get("unresolved"):
        return "delivery_unknown", "REVIEW_DELIVERY_UNKNOWN", attempt, None
    code = view.get("code")
    reason = code if isinstance(code, str) else f"REVIEW_ATTEMPT_{state}"
    if "HEAD_MOVED" in reason:
        return "invalidated", "REVIEW_HEAD_MOVED_BEFORE_SEND", attempt, None
    return "failed", _code(reason), attempt, None
