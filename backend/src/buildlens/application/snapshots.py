"""Snapshot orchestration and infrastructure ports."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from threading import Lock
from typing import Protocol
from uuid import UUID, uuid4

from buildlens.application.fingerprinting import FingerprintResult, SnapshotFingerprinter
from buildlens.application.projects import ProjectNotFoundError
from buildlens.domain.entities import Artifact, Project, ProjectVersion
from buildlens.domain.inspection import InspectionResult


class SnapshotNotFoundError(Exception):
    pass


class ScanBusyError(Exception):
    pass


class SnapshotConflictError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class FileEvidence:
    """What one eligible file contributed: a digest, or why its content is unknown."""

    status: str
    digest: str | None
    size_bytes: int | None
    diagnostic: str | None


@dataclass(frozen=True, slots=True)
class RepositoryComparison:
    """The repository now, against the latest snapshot. Computed, never stored.

    ``unchanged`` means a new snapshot would carry the same evidence. Files that were unreadable
    both times are counted in ``uncompared``: they contributed nothing then and would not now, but
    their content is not proven equal.
    """

    snapshot_id: UUID
    unchanged: bool
    reasons: tuple[str, ...]
    added: int
    changed: int
    removed: int
    uncompared: int
    git_changed: bool


@dataclass(frozen=True, slots=True)
class SnapshotItem:
    id: UUID
    sequence: int
    scan_completed_at: datetime
    scan_status: str
    branch: str | None
    head_commit: str | None
    dirty: bool | None


class SnapshotStore(Protocol):
    def get_project(self, project_id: UUID) -> Project | None: ...
    def latest(self, project_id: UUID) -> ProjectVersion | None: ...
    def get_snapshot(self, project_id: UUID, snapshot_id: UUID) -> ProjectVersion | None: ...
    def artifacts(
        self, project_id: UUID, snapshot_id: UUID, limit: int, offset: int
    ) -> tuple[list[Artifact], int]: ...
    def changes(
        self, project_id: UUID, snapshot_id: UUID, limit: int, offset: int
    ) -> tuple[list[dict[str, object]], int]: ...
    def save(self, version: ProjectVersion, artifacts: list[Artifact]) -> ProjectVersion: ...
    def file_evidence(self, snapshot_id: UUID) -> dict[str, FileEvidence]: ...
    def page(
        self, project_id: UUID, limit: int, before: tuple[int, UUID] | None
    ) -> list[SnapshotItem]: ...


class RepositoryInspector(Protocol):
    def inspect(
        self, root_path: str, previous_canonical_root: str | None = None
    ) -> InspectionResult: ...


@dataclass(frozen=True, slots=True)
class ArtifactPage:
    items: list[Artifact]
    total: int
    limit: int
    offset: int


def _git_identity(version: ProjectVersion) -> tuple[object, ...] | None:
    git = version.git_metadata
    return (git.state, git.branch, git.head_commit, git.dirty) if git else None


class SnapshotService:
    """Coordinates an inspection outside of a short aggregate save transaction."""

    def __init__(
        self,
        store: SnapshotStore,
        inspector: RepositoryInspector,
        fingerprinter: SnapshotFingerprinter,
        scan_lock: Lock | None = None,
    ) -> None:
        self._store = store
        self._inspector = inspector
        self._scan_lock = scan_lock or Lock()
        self._fingerprinter = fingerprinter

    def create(self, project_id: UUID) -> ProjectVersion:
        project = self._store.get_project(project_id)
        if project is None:
            raise ProjectNotFoundError(f"Project {project_id} was not found.")
        if not self._scan_lock.acquire(blocking=False):
            raise ScanBusyError("Another repository inspection is already running.")
        try:
            previous = self._store.latest(project_id)
            provisional, fingerprints, policy_version = self._observe(project, previous)
            version = replace(
                provisional,
                scan_completed_at=datetime.now(UTC),
                fingerprint_coverage=fingerprints.coverage,
                content_manifest=fingerprints.manifest,
                root_observation=fingerprints.root_observation,
                eligibility_provenance={
                    "policy_version": policy_version,
                    "ignore": "evaluated",
                },
            )
            return self._store.save(version, fingerprints.artifacts)
        finally:
            self._scan_lock.release()

    def _observe(
        self, project: Project, previous: ProjectVersion | None
    ) -> tuple[ProjectVersion, FingerprintResult, str]:
        """Inspect and fingerprint the repository; the caller holds the scan lock."""
        result = self._inspector.inspect(
            project.root_path, previous.canonical_root if previous else None
        )
        provisional = ProjectVersion(
            id=uuid4(),
            project_id=project.id,
            label=None,
            created_at=result.scan_completed_at,
            canonical_root=result.canonical_root,
            scan_started_at=result.scan_started_at,
            scan_completed_at=result.scan_completed_at,
            scan_status=result.scan_status,
            policy_version=result.policy_version,
            git_metadata=result.git_metadata,
            warnings=result.warnings,
            summary=result.summary,
            predecessor_id=previous.id if previous else None,
        )
        artifacts = [
            Artifact(
                uuid4(),
                provisional.id,
                item.kind,
                item.locator,
                result.scan_completed_at,
                item.metadata,
            )
            for item in result.artifacts
        ]
        fingerprints = self._fingerprinter.fingerprint(
            result.canonical_root, artifacts, result.root_observation
        )
        return provisional, fingerprints, result.policy_version

    def compare(self, project_id: UUID) -> RepositoryComparison:
        """Would a new snapshot carry different evidence? Costs a full scan and stores nothing."""
        project = self._store.get_project(project_id)
        if project is None:
            raise ProjectNotFoundError(f"Project {project_id} was not found.")
        if not self._scan_lock.acquire(blocking=False):
            raise ScanBusyError("Another repository inspection is already running.")
        try:
            latest = self._store.latest(project_id)
            if latest is None:
                raise SnapshotNotFoundError("No repository snapshot exists for this project.")
            observed, fingerprints, _ = self._observe(project, latest)
        finally:
            self._scan_lock.release()
        before = self._store.file_evidence(latest.id)
        now = {
            item.locator: FileEvidence(
                item.fingerprint_status,
                item.content_fingerprint.digest if item.content_fingerprint else None,
                item.metadata.size_bytes if item.metadata else None,
                item.fingerprint_diagnostic,
            )
            for item in fingerprints.artifacts
            if item.fingerprint_status in {"fingerprinted", "unavailable"}
        }
        changed = uncompared = 0
        for locator in before.keys() & now.keys():
            old, new = before[locator], now[locator]
            if old.digest is not None and new.digest is not None:
                changed += old.digest != new.digest
            elif old == new:
                uncompared += 1
            else:
                changed += 1
        added, removed = len(now.keys() - before.keys()), len(before.keys() - now.keys())
        reasons = tuple(
            code
            for code, applies in (
                ("CONTENT_CHANGED", bool(added or removed or changed)),
                (
                    "REPOSITORY_ROOT_CHANGED",
                    fingerprints.root_observation != latest.root_observation,
                ),
                ("SCAN_POLICY_CHANGED", observed.policy_version != latest.policy_version),
                ("SCAN_COVERAGE_CHANGED", observed.scan_status != latest.scan_status),
            )
            if applies
        )
        return RepositoryComparison(
            latest.id,
            not reasons,
            reasons,
            added,
            changed,
            removed,
            uncompared,
            _git_identity(observed) != _git_identity(latest),
        )

    def page(
        self, project_id: UUID, limit: int, before: tuple[int, UUID] | None
    ) -> tuple[list[SnapshotItem], tuple[int, UUID] | None]:
        """Completed snapshots, newest first, with the position after the last one shown."""
        self._require_project(project_id)
        rows = self._store.page(project_id, limit + 1, before)
        shown = rows[:limit]
        return shown, (shown[-1].sequence, shown[-1].id) if len(rows) > limit else None

    def latest(self, project_id: UUID) -> ProjectVersion:
        self._require_project(project_id)
        version = self._store.latest(project_id)
        if version is None:
            raise SnapshotNotFoundError("No repository snapshot exists for this project.")
        return version

    def get(self, project_id: UUID, snapshot_id: UUID) -> ProjectVersion:
        self._require_project(project_id)
        version = self._store.get_snapshot(project_id, snapshot_id)
        if version is None:
            raise SnapshotNotFoundError("Repository snapshot was not found.")
        return version

    def artifact_page(
        self, project_id: UUID, snapshot_id: UUID, limit: int, offset: int
    ) -> ArtifactPage:
        self.get(project_id, snapshot_id)
        items, total = self._store.artifacts(project_id, snapshot_id, limit, offset)
        return ArtifactPage(items, total, limit, offset)

    def change_page(
        self, project_id: UUID, snapshot_id: UUID, limit: int, offset: int
    ) -> tuple[list[dict[str, object]], int]:
        self.get(project_id, snapshot_id)
        return self._store.changes(project_id, snapshot_id, limit, offset)

    def _require_project(self, project_id: UUID) -> None:
        if self._store.get_project(project_id) is None:
            raise ProjectNotFoundError(f"Project {project_id} was not found.")
