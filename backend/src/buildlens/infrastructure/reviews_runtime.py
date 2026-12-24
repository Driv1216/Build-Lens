"""Composition for Stage 37 semantic review (constructed lazily on first use).

* :class:`SnapshotTrees` reads admitted snapshot inventories and verified exact bytes through
  the supervised secure reader bound to the snapshot's observed root identity.
* :class:`CheckpointBuilds` reads a sealed Build baseline and a checkpoint retained by the same
  run from the run's private checkpoint store (requires the Build workspace).
* :class:`OwnerRules` returns the owner's current immutable architecture rule revision.
* :class:`ExternalPullRequests` reuses the Wave 1 ``ExternalService``: completed
  ``github.pull_request`` and ``github.pull_request_files`` reads, and governed
  ``github.create_review`` previews, approvals and attempts. Nothing here contacts a provider
  on its own; every remote effect goes through Wave 1 permits and approvals.
* Build receipts, project decisions and local merge bases come from ``reviews_evidence``.

No model pass is composed: without a separately approved hypothesis port the model stage
reports ``not_configured`` and the complete local route still runs.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Any, cast
from uuid import UUID

from buildlens.application.external_actions import Actor
from buildlens.application.reviews_ports import (
    FilePage,
    PullRequestObservation,
    SideTree,
    SourceBytes,
    TreeEntry,
)
from buildlens.application.reviews_service import ReviewService, ReviewSettings
from buildlens.application.source_ports import SourceReadError
from buildlens.application.tools import ToolError, Work
from buildlens.core.config import Settings
from buildlens.domain.architecture_rules import RuleSet
from buildlens.domain.external import ContentSource, Json, PreviewRequest
from buildlens.domain.reviews import DEFAULT_LIMITS, review_digest, review_error
from buildlens.infrastructure.persistence.reviews import SqlAlchemyReviewStore
from buildlens.infrastructure.reviews_evidence import (
    BuildReceipts,
    LocalMergeBases,
    ProjectDecisions,
)
from buildlens.infrastructure.reviews_parser import ReviewSourceParser

_PAGE = 500
_READ_SECONDS = 5.0


# ------------------------------------------------------------------ local snapshots


class SnapshotTrees:
    def __init__(self, state: Any) -> None:
        self._state = state
        self._lock = Lock()
        self._reader: Any = None

    def _store(self) -> Any:
        from buildlens.infrastructure.persistence.snapshots import SqlAlchemySnapshotStore

        return SqlAlchemySnapshotStore(self._state.session_factory)

    def _version(self, project: UUID, snapshot: UUID) -> Any:
        version = self._store().get_snapshot(project, snapshot)
        if version is None:
            raise review_error("not_found", "REVIEW_SNAPSHOT_NOT_FOUND")
        return version

    def tree(self, project: UUID, snapshot: UUID, limit: int) -> SideTree:
        version = self._version(project, snapshot)
        store = self._store()
        entries: dict[str, TreeEntry] = {}
        offset = 0
        total = 0
        gaps: list[str] = []
        while offset < limit:
            items, total = store.artifacts(project, snapshot, min(_PAGE, limit - offset), offset)
            if not items:
                break
            offset += len(items)
            for item in items:
                if item.kind != "file":
                    continue
                metadata = item.metadata
                excluded = metadata is not None and metadata.inventory_status == "excluded"
                content = item.content_fingerprint
                fingerprint = (
                    content.digest
                    if content is not None and item.fingerprint_status == "fingerprinted"
                    else None
                )
                entries[item.locator] = TreeEntry(
                    path=item.locator,
                    fingerprint=fingerprint,
                    mode=None,
                    size=item.fingerprint_size_bytes
                    or (metadata.size_bytes if metadata is not None else None),
                    content=metadata.content_hint if metadata is not None else "unknown",
                    excluded=excluded,
                    reason=(
                        metadata.exclusion_reasons[0][:80]
                        if excluded and metadata is not None and metadata.exclusion_reasons
                        else None
                    ),
                )
        if total > limit:
            gaps.append("SNAPSHOT_INVENTORY_CAP")
        if version.scan_status != "complete":
            gaps.append("SNAPSHOT_SCAN_PARTIAL")
        if version.legacy_unverified:
            gaps.append("SNAPSHOT_LEGACY_UNVERIFIED")
        git = version.git_metadata
        return SideTree(
            authority="snapshot",
            identifier=str(snapshot),
            entries=entries,
            complete=not gaps,
            commit=git.head_commit if git is not None else None,
            dirty=git.dirty if git is not None else None,
            gaps=tuple(gaps),
        )

    def read(self, project: UUID, snapshot: UUID, path: str, limit: int) -> SourceBytes:
        version = self._version(project, snapshot)
        observation = version.root_observation or {}
        if (
            not version.canonical_root
            or version.legacy_unverified
            or not {"device", "inode"} <= observation.keys()
        ):
            raise review_error("unavailable", "REVIEW_VERIFIED_ROOT_UNAVAILABLE")
        identity = (int(str(observation["device"])), int(str(observation["inode"])))
        with self._lock:
            if self._reader is None:
                from buildlens.infrastructure.structural.supervisor import (
                    SupervisedSourceReader,
                )

                settings: Settings = self._state.settings
                self._reader = SupervisedSourceReader(settings.structure_artifact_timeout_seconds)
            try:
                result = self._reader.read_with_timeout(
                    version.canonical_root, path, limit, identity, _READ_SECONDS
                )
            except SourceReadError as error:
                raise review_error("unavailable", "REVIEW_SOURCE_" + error.code) from None
        data = cast(bytes, result.data)
        return SourceBytes(
            data, hashlib.sha256(data).hexdigest(), receipt=f"snapshot:{snapshot}:{path}"[:300]
        )

    def close(self) -> None:
        with self._lock:
            if self._reader is not None:
                self._reader.close()
                self._reader = None


# ------------------------------------------------------------------ Build checkpoints


class CheckpointBuilds:
    def __init__(self, state: Any) -> None:
        self._state = state

    def _store(self, run: UUID) -> Any:
        settings: Settings = self._state.settings
        if not settings.build_enabled or not settings.build_workspace_root:
            raise review_error("disabled", "BUILD_DISABLED")
        root = Path(settings.build_workspace_root)
        if not root.is_absolute() or root.is_symlink() or not root.is_dir():
            raise review_error("unavailable", "BUILD_PRIVATE_ROOT_REQUIRED")
        from buildlens.infrastructure.build_checkpoints import GitCheckpoints

        return GitCheckpoints(root, run, settings.build_workspace_quota_bytes)

    def _tree(self, run: UUID, checkpoint: str) -> SideTree:
        from buildlens.infrastructure.build_checkpoints import CheckpointStoreError

        try:
            index = self._store(run).index(checkpoint, Work(monotonic() + 20))
        except (CheckpointStoreError, ToolError, OSError):
            raise review_error("unavailable", "REVIEW_BUILD_CHECKPOINT_UNAVAILABLE") from None
        entries = {
            path: TreeEntry(
                path=path,
                fingerprint=item.fingerprint,
                mode="100755" if item.executable else "100644",
                size=item.size,
                content="unknown",
            )
            for path, item in index.files.items()
        }
        return SideTree(
            authority="build_checkpoint", identifier=checkpoint, entries=entries, complete=True
        )

    def sealed(self, project: UUID, run: UUID, checkpoint: str) -> tuple[SideTree, SideTree]:
        from buildlens.infrastructure.persistence.builds import SqlAlchemyBuilds

        try:
            record = SqlAlchemyBuilds(self._state.session_factory).get(project, run)
        except ToolError:
            raise review_error("not_found", "REVIEW_BUILD_NOT_FOUND") from None
        if checkpoint != record.checkpoint and checkpoint not in record.checkpoints:
            raise review_error("invalid", "REVIEW_BUILD_CHECKPOINT_NOT_RETAINED")
        # The run pins its baseline; a run without one cannot be compared.
        return self._tree(run, record.grant.baseline), self._tree(run, checkpoint)

    def read(self, project: UUID, run: UUID, checkpoint: str, path: str, limit: int) -> SourceBytes:
        from buildlens.infrastructure.build_checkpoints import CheckpointStoreError

        try:
            file = self._store(run).read(checkpoint, path, Work(monotonic() + 10))
        except (CheckpointStoreError, ToolError, OSError, KeyError):
            raise review_error("unavailable", "REVIEW_BUILD_READ_UNAVAILABLE") from None
        if len(file.content) > limit:
            raise review_error("exhausted_budget", "REVIEW_SOURCE_TOO_LARGE")
        return SourceBytes(
            file.content, file.fingerprint, receipt=f"build:{run}:{checkpoint[:16]}:{path}"[:300]
        )


# ------------------------------------------------------------------ owner rules


class OwnerRules:
    def __init__(self, state: Any) -> None:
        self._state = state

    def current(self, project: UUID) -> RuleSet | None:
        from buildlens.infrastructure.persistence.architecture_rules import (
            SqlAlchemyArchitectureRuleStore,
        )

        return SqlAlchemyArchitectureRuleStore(self._state.session_factory).get(project, None)


# ------------------------------------------------------------------ Stage 35 pull requests


class ExternalPullRequests:
    def __init__(self, state: Any) -> None:
        self._state = state

    def _service(self) -> Any:
        if not self._state.settings.external_connections_enabled:
            raise review_error("disabled", "EXTERNAL_DISABLED")
        from buildlens.infrastructure.external_runtime import external_runtime

        return external_runtime(self._state).service

    async def _completed(
        self, project: UUID, attempt: UUID, operation: str
    ) -> tuple[Json, Json, Json]:
        service = self._service()
        view = await service.attempt(project, attempt)
        try:
            preview = await service.get_preview(project, UUID(str(view["preview"])))
        except (KeyError, ValueError):
            raise review_error("invalid", "REVIEW_GITHUB_ATTEMPT_INVALID") from None
        if view.get("operation") != operation or view.get("state") != "succeeded":
            raise review_error("invalid", "REVIEW_GITHUB_ATTEMPT_NOT_A_COMPLETED_READ")
        observation = view.get("observation")
        data = observation.get("data") if isinstance(observation, dict) else None
        payload = preview.get("payload")
        arguments = payload.get("arguments") if isinstance(payload, dict) else None
        if not isinstance(data, dict) or not isinstance(arguments, dict):
            raise review_error("invalid", "REVIEW_GITHUB_ATTEMPT_INVALID")
        if data.get("outcome") not in {"complete", "partial"}:
            raise review_error("invalid", "REVIEW_GITHUB_READ_INCOMPLETE")
        return cast(Json, view), cast(Json, data), cast(Json, arguments)

    async def pull_request(self, project: UUID, attempt: UUID) -> PullRequestObservation:
        view, data, arguments = await self._completed(project, attempt, "github.pull_request")
        items = data.get("items")
        item = items[0] if isinstance(items, list) and items else None
        if not isinstance(item, dict):
            raise review_error("invalid", "REVIEW_PULL_REQUEST_UNOBSERVED")
        changed = item.get("changed_files")
        return PullRequestObservation(
            attempt=attempt,
            connection=UUID(str(view["connection"])),
            repository=str(view.get("resource", "")),
            pull_number=int(str(arguments.get("pull_number", 0))),
            state=str(item.get("state", "unknown")),
            head_commit=str(item.get("head.sha", "")),
            base_tip=str(item.get("base.sha", "")),
            changed_files=changed if isinstance(changed, int) else None,
            observed={
                "digest": review_digest(item, domain="review-pr-observation.v1"),
                "result_digest": view.get("result_digest"),
            },
        )

    async def file_page(self, project: UUID, attempt: UUID) -> FilePage:
        view, data, arguments = await self._completed(project, attempt, "github.pull_request_files")
        items = data.get("items")
        gaps = data.get("gaps")
        continuation = data.get("continuation")
        page = arguments.get("page", 1)
        return FilePage(
            attempt=attempt,
            connection=UUID(str(view["connection"])),
            pull_number=int(str(arguments.get("pull_number", 0))),
            page=page if isinstance(page, int) else 1,
            rows=tuple(row for row in items if isinstance(row, dict))
            if isinstance(items, list)
            else (),
            gaps=tuple(str(gap) for gap in gaps) if isinstance(gaps, list) else (),
            continuation=continuation if isinstance(continuation, str) else None,
        )

    async def connection_revision(self, project: UUID, connection: UUID) -> tuple[int, str]:
        view = await self._service().connection(project, connection)
        if view.get("status") != "active":
            raise review_error("stale_authority", "REVIEW_CONNECTION_NOT_ACTIVE")
        if view.get("provider") != "github":
            raise review_error("invalid", "REVIEW_CONNECTION_NOT_GITHUB")
        return int(view["revision"]), str(view["resource"])

    async def preview_review(
        self,
        project: UUID,
        actor: Actor,
        request_id: UUID,
        connection: UUID,
        connection_revision: int,
        arguments: Json,
        evidence: Any,
    ) -> Json:
        request = PreviewRequest(
            request_id=request_id,
            connection=connection,
            operation="github.create_review",
            arguments=arguments,
            content_sources=(ContentSource(kind="generated_review", field="body"),),
            evidence_refs=tuple(str(item)[:200] for item in evidence)[:32],
            expected_connection_revision=connection_revision,
        )
        return cast(Json, await self._service().preview(project, actor, request))

    async def approve(
        self, project: UUID, actor: Actor, preview: UUID, preview_digest: str, request_id: UUID
    ) -> Json:
        return cast(
            Json, await self._service().approve(project, actor, preview, preview_digest, request_id)
        )

    async def attempt(self, project: UUID, attempt: UUID) -> Json:
        return cast(Json, await self._service().attempt(project, attempt))


# ------------------------------------------------------------------ composition


@dataclass
class ReviewsRuntime:
    service: ReviewService
    snapshots: SnapshotTrees

    async def close(self) -> None:
        self.snapshots.close()


def review_settings(settings: Settings) -> ReviewSettings:
    return ReviewSettings(
        enabled=settings.reviews_enabled,
        external_enabled=settings.external_connections_enabled,
        publication_enabled=settings.external_review_publication_enabled,
        matcher_mode=settings.review_matcher_mode,
        limits=DEFAULT_LIMITS,
    )


def build_reviews_runtime(state: Any) -> ReviewsRuntime:
    settings: Settings = state.settings
    snapshots = SnapshotTrees(state)
    service = ReviewService(
        SqlAlchemyReviewStore(state.session_factory),
        snapshots,
        ReviewSourceParser(),
        OwnerRules(state),
        review_settings(settings),
        builds=CheckpointBuilds(state),
        pull_requests=ExternalPullRequests(state),
        execution=BuildReceipts(state),
        memory=ProjectDecisions(state),
        merge_bases=LocalMergeBases(state),
    )
    return ReviewsRuntime(service, snapshots)


def reviews_runtime(state: Any) -> ReviewsRuntime:
    with state.reviews_lock:
        box: list[Any] = state.reviews_runtime_box
        if not box:
            box.append(build_reviews_runtime(state))
        runtime: ReviewsRuntime = box[0]
        return runtime
