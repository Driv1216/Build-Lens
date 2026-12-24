"""Typed ports for Stage 36 reusable engineering skills. Infrastructure implements each one.

* :class:`SkillStore` - PostgreSQL persistence (short transactions, CAS transitions).
* :class:`ArtifactQuarantine` - bounded private storage of screened package bytes, outside
  every checkout. Bytes are only read back for on-demand reference loading.
* :class:`PackageInspector` - restricted parsing (YAML front matter, strict JSON manifest,
  bounded ZIP reading) and whole-package screening.
* :class:`NativeOperations` - the native tool dispatcher (``application/tools.py``) under a
  skill-run scope. Reserved ``run_test`` and live reads are never reachable.
* :class:`LinkedRecords` - read-only inspection of already-authorized Plan, Build,
  verification, Investigator and external records. Linking never starts or approves them.
* :class:`ExternalReads` - read access to Stage 35 attempts and previews through the Wave 1
  :class:`~buildlens.application.external_actions.ExternalService`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from buildlens.application.external_ports import Page
from buildlens.domain.build_verification import VerificationObligation
from buildlens.domain.skills import (
    ImportSession,
    PlanBinding,
    ScreenedPackage,
    SkillAuditEvent,
    SkillPackage,
    SkillRun,
    SkillRunStep,
    SkillVersion,
    StepStatus,
    StoredResponse,
    TrustEvent,
)
from buildlens.domain.tools import Json, Result

FileKind = Literal["file", "directory", "symlink", "submodule", "device"]


@dataclass(frozen=True, slots=True)
class RawFile:
    """One candidate package entry before screening (path relative to the package root)."""

    path: str
    data: bytes
    executable: bool = False
    kind: FileKind = "file"


@dataclass(frozen=True, slots=True)
class Inspection:
    package: ScreenedPackage
    contents: Mapping[str, bytes]
    gaps: tuple[str, ...] = ()
    script_requirements: tuple[str, ...] = ()
    """Bundled scripts that instructions or references direct a reader to run. BuildLens never
    runs them, so they keep the procedure guidance-only (never silently skipped)."""


@dataclass(frozen=True, slots=True)
class GithubObservation:
    """A completed Stage 35 ``github.file_contents`` read: a directory listing or one file."""

    attempt: UUID
    connection: UUID
    resource: str
    path: str
    ref: str
    outcome: str
    items: tuple[Json, ...]
    gaps: tuple[str, ...]
    continuation: str | None


@dataclass(frozen=True, slots=True)
class BuiltinPackage:
    """A reviewed built-in release: package files, the release content digest that the
    screened package must reproduce, and its regression fixture identifiers."""

    name: str
    files: tuple[RawFile, ...]
    release_digest: str
    fixtures: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class LinkInspection:
    """A qualified view of a linked native record. ``outcome`` maps to a typed branch."""

    outcome: Literal["satisfied", "failed", "unavailable"]
    code: str
    reference: str
    observed: Json = field(default_factory=dict)
    remote_observation: bool = False
    obligations: tuple[VerificationObligation, ...] = ()
    plan: PlanBinding | None = None


class Clock(Protocol):
    def now(self) -> datetime: ...

    def epoch(self) -> float: ...


class PackageInspector(Protocol):
    def inspect_zip(self, data: bytes) -> Inspection: ...

    def inspect_files(
        self, files: Sequence[RawFile], *, root: str | None, archive_digest: str | None
    ) -> Inspection: ...

    def github_files(
        self, observations: Sequence[GithubObservation], root: str
    ) -> list[RawFile]: ...


class ArtifactQuarantine(Protocol):
    def put(self, project: UUID, contents: Mapping[str, bytes]) -> tuple[str, int]:
        """Store screened bytes; returns the content-addressed key and stored byte count."""
        ...

    def read(self, project: UUID, key: str, path: str, limit: int) -> bytes: ...

    def discard(self, project: UUID, key: str) -> None: ...


class NativeOperations(Protocol):
    def available(self, tool: str) -> tuple[bool, str | None]: ...

    def authority(self, project: UUID, snapshot: UUID) -> Json: ...

    def invoke(
        self,
        project: UUID,
        snapshot: UUID,
        snapshots: tuple[UUID, ...],
        tool: str,
        arguments: Json,
        *,
        run: UUID,
        fence: int,
        checkpoint: int,
        seconds: float,
    ) -> Result: ...

    def list_files(
        self, project: UUID, snapshot: UUID, prefix: str, after: str, limit: int
    ) -> tuple[list[Json], str | None]: ...

    def read_text(self, project: UUID, snapshot: UUID, locator: str, limit: int) -> bytes: ...


class LinkedRecords(Protocol):
    def available(self, kind: str) -> tuple[bool, str | None]: ...

    async def inspect(self, project: UUID, kind: str, record: Mapping[str, UUID]) -> LinkInspection:
        """Read-only. Linking never starts, approves or re-runs the linked workflow."""
        ...

    def plan_obligations(
        self, project: UUID, plan: UUID, revision: UUID, strategy: str
    ) -> tuple[PlanBinding, tuple[VerificationObligation, ...]]: ...


class ExternalReads(Protocol):
    async def github_observation(self, project: UUID, attempt: UUID) -> GithubObservation: ...


class SkillStore(Protocol):
    # idempotency and audit
    def stored_response(
        self, project: UUID, request_id: UUID, operation: str
    ) -> StoredResponse | None: ...

    def store_response(self, project: UUID, response: StoredResponse) -> StoredResponse: ...

    def append_audit(self, event: SkillAuditEvent) -> None: ...

    def list_audit(self, project: UUID, cursor: str | None, limit: int) -> Page: ...

    # import sessions
    def insert_session(self, session: ImportSession, audit: SkillAuditEvent) -> ImportSession: ...

    def session(self, project: UUID, session: UUID) -> ImportSession: ...

    def append_chunk(
        self, session: ImportSession, offset: int, data: bytes, at: datetime
    ) -> ImportSession: ...

    def chunks(self, project: UUID, session: UUID, limit: int) -> bytes: ...

    def settle_session(
        self, session: ImportSession, expected_revision: int, audit: SkillAuditEvent
    ) -> ImportSession: ...

    # packages and versions
    def package_by_name(self, project: UUID, namespace: str, name: str) -> SkillPackage | None: ...

    def package(self, project: UUID, package: UUID) -> SkillPackage: ...

    def insert_version(
        self,
        package: SkillPackage,
        version: SkillVersion,
        audit: SkillAuditEvent,
        *,
        new_package: bool,
    ) -> SkillVersion: ...

    def version(self, project: UUID, version: UUID) -> SkillVersion: ...

    def version_by_digest(
        self, project: UUID, package: UUID, content_digest: str
    ) -> SkillVersion | None: ...

    def find_version(
        self, project: UUID, namespace: str, name: str, content_digest: str
    ) -> SkillVersion | None: ...

    def list_versions(
        self,
        project: UUID,
        cursor: str | None,
        limit: int,
        *,
        trust: tuple[str, ...] | None = None,
    ) -> Page: ...

    def discoverable(self, project: UUID, limit: int) -> list[SkillVersion]: ...

    def dependents(self, project: UUID, version: UUID) -> list[UUID]: ...

    def trust_events(self, project: UUID, version: UUID) -> list[TrustEvent]: ...

    def record_trust(
        self,
        version: SkillVersion,
        expected_revision: int,
        event: TrustEvent,
        current_pointer: UUID | None | Literal["keep"],
        audit: SkillAuditEvent,
    ) -> SkillVersion: ...

    # runs and steps
    def insert_run(
        self, run: SkillRun, steps: Sequence[SkillRunStep], audit: SkillAuditEvent
    ) -> SkillRun: ...

    def run(self, project: UUID, run: UUID) -> SkillRun: ...

    def list_runs(self, project: UUID, cursor: str | None, limit: int) -> Page: ...

    def steps(self, project: UUID, run: UUID) -> list[SkillRunStep]: ...

    def transition_step(
        self,
        step: SkillRunStep,
        expected_generation: int,
        expected_status: tuple[StepStatus, ...],
        run: SkillRun,
        expected_run_revision: int,
        audit: SkillAuditEvent | None,
        trusted: tuple[UUID, ...] = (),
    ) -> tuple[SkillRun, SkillRunStep]:
        """Compare-and-set one step row on ``(project, run, ordinal, generation)`` together
        with its run row. Raises ``revision_conflict`` when either moved. Admissions pass the
        pinned versions as ``trusted``: each must be approved in the same transaction, else
        ``SKILL_VERSION_REVOKED`` or ``SKILL_VERSION_UNTRUSTED`` and nothing changes."""
        ...

    def close_run(
        self,
        run: SkillRun,
        expected_revision: int,
        steps: Sequence[SkillRunStep],
        audit: SkillAuditEvent,
    ) -> None:
        """Write a finished run and the open steps it closes together, or nothing. Every step
        carries its next generation."""
        ...

    def update_run(
        self, run: SkillRun, expected_revision: int, audit: SkillAuditEvent | None
    ) -> SkillRun: ...
