"""Stage 36 reusable engineering skills: imports, trust, discovery and the native run engine.

The native skill service is the sole owner of versioned skill runs and their step records.
``skill_run`` is deliberately *not* a workflow of the generic runtime dispatcher
(``domain/agent_runtime.py``, ``application/agent_runtime.py``,
``application/runtime_native.py``, ``api/runtime_routes.py``): its two definitions route
through investigation or verification services. A skill links to an already authorized
investigation or verification record and inspects its qualified result instead.

Run engine conventions (shared with the existing runtime): one bounded unit per request; one
durable step row per run and ordinal advanced by compare-and-set on its expected generation;
the pending native request ID is persisted before dispatch; nothing is held locked across I/O;
every resume rereads trust, revocation, policy and input authority. A step is never executed
twice: a dispatch interrupted by a crash settles as ``unavailable`` with an unknown outcome
instead of being re-run, on the next read of the run or the next advance. Trust is read again
inside the transaction that admits a step, so no step starts after a committed revocation.
Cancelling or fencing a run closes every open step and the run together.

Trust decisions are terminal-only and bind the exact closure digest. Quarantined, rejected
and revoked packages never appear in model-facing discovery. Bundled scripts are never run.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal, TypeVar, cast
from uuid import UUID, uuid4

from pydantic import JsonValue

from buildlens.application.external_actions import Actor
from buildlens.application.external_ports import Page
from buildlens.application.external_trace import correlation, projection
from buildlens.application.skills_ports import (
    ArtifactQuarantine,
    BuiltinPackage,
    Clock,
    ExternalReads,
    Inspection,
    LinkedRecords,
    NativeOperations,
    PackageInspector,
    RawFile,
    SkillStore,
)
from buildlens.application.skills_validator import (
    Expansion,
    check_include_inputs,
    compile_additive,
    diff_versions,
    expand,
    script_gaps,
    validate_manifest,
)
from buildlens.application.tracing import Sink, _active, separate_episode
from buildlens.domain.build_verification import VerificationObligation
from buildlens.domain.external import ExternalError, ImportBudget, Json, bytes_digest, canonical
from buildlens.domain.skills import (
    INSTRUCTIONS_FILE,
    LINK_FIELDS,
    MAX_DEPTH,
    MAX_UPLOAD_CHUNKS,
    PROJECT_NAMESPACE,
    RESERVED_NAMESPACE,
    SETTLED_STEPS,
    SKILL_IMPORT_BUDGET,
    SKILLS_VERSION,
    SNAPSHOT_ARGUMENT,
    TERMINAL_RUN_STATES,
    UPLOAD_SECONDS,
    ArtifactRef,
    DependencyPin,
    ExpandedStep,
    Finding,
    ImportSession,
    InputSpec,
    NativeOutcome,
    PlanBinding,
    Provenance,
    ResolvedBinding,
    RunState,
    RunUsage,
    SkillAuditEvent,
    SkillManifest,
    SkillPackage,
    SkillResult,
    SkillRun,
    SkillRunStep,
    SkillVersion,
    SourceKind,
    StepLink,
    StepStatus,
    StopCondition,
    StoredResponse,
    TrustDecision,
    TrustEvent,
    VerificationOutcome,
    closure_digest,
    operation,
    skill_digest,
    skill_error,
)

T = TypeVar("T")
SubjectKind = Literal["import", "package", "version", "trust", "run", "step", "discovery"]
_TRACE_OPERATIONS = frozenset(
    {"skills.import", "skills.trust", "skills.discover", "skills.run", "skills.advance"}
)
_DISPATCH_GRACE_SECONDS = 60.0
_REVOKED_CODES = frozenset({"SKILL_VERSION_REVOKED", "SKILL_VERSION_UNTRUSTED"})
_OPEN_STEPS: frozenset[str] = frozenset({"pending", "waiting_approval"})
_CLOSE_ATTEMPTS = 6
_STEP_SECONDS = 30.0
_DESCRIPTION_LIMIT = 240
_WORD = re.compile(r"[a-z0-9]{3,}")


@dataclass(frozen=True, slots=True)
class SkillSettings:
    enabled: bool = False
    imports_enabled: bool = False
    external_enabled: bool = False
    budget: ImportBudget = SKILL_IMPORT_BUDGET
    upload_seconds: int = UPLOAD_SECONDS


@dataclass(frozen=True, slots=True)
class _Observation:
    """What an admitted step produced, before it is settled."""

    updates: dict[str, object]
    evidence: int = 0
    loaded: int = 0
    provider: int = 0


def _unavailable(code: str) -> _Observation:
    return _Observation({"status": "unavailable", "outcome": "unavailable", "code": _code(code)})


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)

    def epoch(self) -> float:
        return time.time()


class SkillTrace:
    """Allowlisted metadata spans only (opaque correlation, counters, states, codes). Package
    text, paths, inputs and outputs never reach a trace. Trace loss never changes authority."""

    def __init__(self, sink: Sink | None) -> None:
        self._sink = sink

    def operation(self, project: UUID, name: str) -> AbstractContextManager[None]:
        if name not in _TRACE_OPERATIONS:
            raise ValueError("Unregistered skill trace operation")
        return cast(AbstractContextManager[None], separate_episode(self._sink, project, name))

    def record(self, **attributes: object) -> None:
        try:
            current = _active.get()
            if current is None or current[1] is None:
                return
            kept = projection(attributes) | {"producer": SKILLS_VERSION}
            current[0].record(current[1], "skills", kept)
        except Exception:
            return


def _code(value: str) -> str:
    cleaned = re.sub(r"[^A-Z0-9_]", "_", value.upper())[:80]
    return cleaned or "UNKNOWN"


def version_view(version: SkillVersion, *, model_facing: bool = False) -> Json:
    """Operator review record. Untrusted text is marked as quoted, untrusted data."""
    if model_facing:
        return {
            "id": str(version.id),
            "name": version.qualified_name,
            "version": version.version,
            "description": version.description[:_DESCRIPTION_LIMIT],
            "source": version.source,
            "guidance_only": version.guidance_only,
            "closure_digest": version.closure_digest,
        }
    data: Json = version.model_dump(mode="json")
    return data | {
        "qualified_name": version.qualified_name,
        "executable": version.executable,
        "untrusted_text": version.trust_status != "approved",
        "operator_trust": "local_operator_is_project_owner",
    }


def session_view(session: ImportSession) -> Json:
    data: Json = session.model_dump(mode="json", exclude={"session_digest"})
    return data


def _matches(query: str | None, version: SkillVersion) -> list[str]:
    if not query:
        return []
    wanted = set(_WORD.findall(query.lower()))
    text = " ".join([version.name, version.title, version.description]).lower()
    return sorted(wanted & set(_WORD.findall(text)))


class SkillService:
    def __init__(
        self,
        store: SkillStore,
        quarantine: ArtifactQuarantine,
        inspector: PackageInspector,
        native: NativeOperations,
        links: LinkedRecords,
        settings: SkillSettings,
        *,
        external: ExternalReads | None = None,
        builtins: Sequence[BuiltinPackage] = (),
        clock: Clock | None = None,
        trace: SkillTrace | None = None,
    ) -> None:
        self._store = store
        self._quarantine = quarantine
        self._inspector = inspector
        self._native = native
        self._links = links
        self._settings = settings
        self._external = external
        self._builtins = tuple(builtins)
        self._clock = clock or SystemClock()
        self._trace = trace or SkillTrace(None)
        self._installed: set[UUID] = set()
        self._inflight: set[tuple[UUID, int]] = set()

    # ------------------------------------------------------------------ shared

    @property
    def settings(self) -> SkillSettings:
        return self._settings

    def _enabled(self) -> None:
        if not self._settings.enabled:
            raise skill_error("disabled", "SKILLS_DISABLED")

    def _imports(self) -> None:
        self._enabled()
        if not self._settings.imports_enabled:
            raise skill_error("disabled", "SKILL_IMPORTS_DISABLED")

    async def _db(self, call: Callable[..., T], *args: object, **kwargs: object) -> T:
        return await asyncio.to_thread(call, *args, **kwargs)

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
    ) -> SkillAuditEvent:
        return SkillAuditEvent(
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
        actor: Actor | None,
        action: str,
        kind: SubjectKind,
        subject: UUID | None,
        error: ExternalError,
    ) -> None:
        """Every denial is audited. If the audit store is unavailable the denial stands."""
        try:
            await self._db(
                self._store.append_audit,
                self._event(project, actor, action, kind, subject, "denied", error.code),
            )
        except Exception:
            raise skill_error("audit_unavailable", "SKILL_AUDIT_UNAVAILABLE") from None

    async def _guarded(
        self,
        project: UUID,
        actor: Actor | None,
        action: str,
        kind: SubjectKind,
        subject: UUID | None,
        work: Awaitable[T],
    ) -> T:
        try:
            return await work
        except ExternalError as error:
            if error.kind not in {"audit_unavailable"}:
                await self._deny(project, actor, action, kind, subject, error)
            raise

    async def _idempotent(
        self,
        project: UUID,
        request_id: UUID,
        operation_name: str,
        content: object,
        compute: Callable[[], Awaitable[Json]],
    ) -> Json:
        """One stored result per (project, request ID, operation); a reused request ID with
        different content is refused."""
        content_hash = skill_digest(content, domain="skill-request.v1")
        stored = await self._db(self._store.stored_response, project, request_id, operation_name)
        if stored is not None:
            if stored.content_hash != content_hash:
                raise skill_error("revision_conflict", "SKILL_REQUEST_ID_REUSED")
            return stored.response
        response = await compute()
        saved = await self._db(
            self._store.store_response,
            project,
            StoredResponse(
                request_id=request_id,
                operation=operation_name,
                content_hash=content_hash,
                response=response,
            ),
        )
        if saved.content_hash != content_hash:
            raise skill_error("revision_conflict", "SKILL_REQUEST_ID_REUSED")
        return saved.response

    # ------------------------------------------------------------------ built-ins

    async def ensure_builtins(self, project: UUID) -> None:
        """Install the reviewed built-in releases into a project on first use. Each must
        reproduce its release digest exactly or it is not installed."""
        if project in self._installed or not self._builtins:
            return
        for builtin in self._builtins:
            try:
                inspection = self._inspector.inspect_files(
                    builtin.files, root=builtin.name, archive_digest=None
                )
            except ExternalError as error:
                await self._deny(project, None, "builtin.install", "package", None, error)
                continue
            if inspection.package.content_digest != builtin.release_digest:
                await self._deny(
                    project,
                    None,
                    "builtin.install",
                    "package",
                    None,
                    skill_error("stale_authority", "SKILL_BUILTIN_RELEASE_DIGEST_MISMATCH"),
                )
                continue
            existing = await self._db(
                self._store.find_version,
                project,
                RESERVED_NAMESPACE,
                inspection.package.front_matter.name,
                inspection.package.content_digest,
            )
            if existing is not None:
                continue
            try:
                await self._register(
                    project,
                    None,
                    inspection,
                    "builtin",
                    Provenance(
                        origin="builtin",
                        publisher_claim="BuildLens release",
                        verified_origin=True,
                        details={"release_digest": builtin.release_digest},
                    ),
                    source_revision=builtin.release_digest,
                    fixtures=builtin.fixtures,
                )
            except ExternalError as error:
                if error.kind != "revision_conflict":
                    raise
        self._installed.add(project)

    # ------------------------------------------------------------------ registration

    def _namespace(self, source: SourceKind, manifest: SkillManifest | None) -> str:
        if source == "builtin":
            namespace = RESERVED_NAMESPACE
        elif source == "project":
            namespace = PROJECT_NAMESPACE
        else:
            namespace = manifest.namespace if manifest is not None else "imported"
            if namespace in {RESERVED_NAMESPACE, PROJECT_NAMESPACE}:
                raise skill_error("denial", "SKILL_RESERVED_NAMESPACE")
        if manifest is not None and manifest.namespace != namespace:
            raise skill_error("denial", "SKILL_NAMESPACE_MISMATCH")
        return namespace

    @staticmethod
    def _unsupported(inspection: Inspection) -> list[str]:
        """Requirements BuildLens can never meet. Every registered operation is supported;
        whether it is *available* in this deployment is decided per run (and shown before
        execution), so a temporarily disabled service never demotes a package."""
        return list(script_gaps(inspection.script_requirements))

    def _availability(self, op: str) -> tuple[bool, str | None]:
        definition = operation(op)
        if definition.kind == "native_tool":
            assert definition.tool is not None
            return self._native.available(definition.tool)
        if definition.kind == "link":
            assert definition.link is not None
            return self._links.available(definition.link)
        return True, None

    async def _pins(
        self, project: UUID, manifest: SkillManifest | None
    ) -> tuple[DependencyPin, ...]:
        if manifest is None:
            return ()
        pins: list[DependencyPin] = []
        for dependency in manifest.dependencies:
            found = await self._db(
                self._store.find_version,
                project,
                dependency.namespace,
                dependency.name,
                dependency.content_digest,
            )
            if found is None:
                raise skill_error("not_found", "SKILL_DEPENDENCY_NOT_IMPORTED")
            if found.version != dependency.version or found.manifest is None:
                raise skill_error("invalid", "SKILL_DEPENDENCY_PIN_MISMATCH")
            nested = max((pin.depth for pin in found.dependencies), default=1)
            if nested + 1 > MAX_DEPTH:
                raise skill_error("exhausted_budget", "SKILL_DEPTH_EXCEEDED")
            for step in manifest.steps:
                if step.include == dependency.alias:
                    check_include_inputs(step, found.manifest)
            pins.append(
                DependencyPin(
                    alias=dependency.alias,
                    version=found.id,
                    namespace=found.namespace,
                    name=found.name,
                    semver=found.version,
                    content_digest=found.content_digest,
                    closure_digest=found.closure_digest,
                    depth=2,
                )
            )
        return tuple(pins)

    async def _register(
        self,
        project: UUID,
        actor: Actor | None,
        inspection: Inspection,
        source: SourceKind,
        provenance: Provenance,
        *,
        source_revision: str | None = None,
        fixtures: tuple[str, ...] = (),
    ) -> SkillVersion:
        package = inspection.package
        manifest = package.manifest
        namespace = self._namespace(source, manifest)
        requested = validate_manifest(manifest) if manifest is not None else ()
        name = package.front_matter.name
        existing_package = await self._db(self._store.package_by_name, project, namespace, name)
        if existing_package is not None and existing_package.source != source:
            raise skill_error("denial", "SKILL_NAME_SHADOWING")
        if existing_package is not None:
            same = await self._db(
                self._store.version_by_digest,
                project,
                existing_package.id,
                package.content_digest,
            )
            if same is not None:
                return same
        pins = await self._pins(project, manifest)
        unsupported = self._unsupported(inspection)
        key, stored = await self._db(self._quarantine.put, project, dict(inspection.contents))
        now = self._clock.now()
        package_record = existing_package or SkillPackage(
            id=uuid4(),
            project=project,
            source=source,
            namespace=namespace,
            name=name,
            created_at=now,
        )
        previous = existing_package.current_version if existing_package else None
        gaps = tuple(sorted(set(provenance.gaps) | set(inspection.gaps)))
        version = SkillVersion(
            id=uuid4(),
            project=project,
            package=package_record.id,
            source=source,
            namespace=namespace,
            name=name,
            version=manifest.version if manifest is not None else "0.0.0",
            title=manifest.title if manifest is not None else name,
            description=package.front_matter.description,
            manifest=manifest,
            front_matter=package.front_matter,
            content_digest=package.content_digest,
            closure_digest=closure_digest(package.content_digest, pins),
            source_revision=source_revision,
            provenance=provenance.model_copy(update={"gaps": gaps}),
            license=package.front_matter.license,
            files=package.files,
            scripts=package.scripts,
            requested_operations=requested,
            unsupported_steps=tuple(unsupported),
            guidance_only=manifest is None or bool(unsupported),
            dependencies=pins,
            artifact=ArtifactRef(key=key, bytes=stored, files=len(package.files)),
            trust_status="approved" if source == "builtin" else "quarantined",
            previous_version=previous,
            regression_fixtures=fixtures,
            created_at=now,
        )
        audit = self._event(
            project,
            actor,
            "version.import",
            "version",
            version.id,
            "recorded",
            "BUILTIN_RELEASE_VERIFIED" if source == "builtin" else "SKILL_QUARANTINED",
            {
                "content_digest": version.content_digest,
                "files": len(version.files),
                "scripts": len(version.scripts),
                "source": source,
            },
        )
        if source == "builtin":
            package_record = package_record.model_copy(update={"current_version": version.id})
        return await self._db(
            self._store.insert_version,
            package_record,
            version,
            audit,
            new_package=existing_package is None,
        )

    # ------------------------------------------------------------------ chunked uploads

    async def open_session(
        self,
        project: UUID,
        actor: Actor,
        request_id: UUID,
        expected_total_bytes: int,
        expected_digest: str,
        publisher_claim: str | None,
    ) -> Json:
        self._imports()

        async def compute() -> Json:
            budget = self._settings.budget
            if expected_total_bytes > budget.aggregate_bytes or expected_total_bytes < 1:
                raise skill_error("exhausted_budget", "SKILL_ARCHIVE_TOO_LARGE")
            if -(-expected_total_bytes // budget.chunk_bytes) > MAX_UPLOAD_CHUNKS:
                raise skill_error("exhausted_budget", "SKILL_TOO_MANY_CHUNKS")
            now = self._clock.now()
            session = ImportSession(
                id=uuid4(),
                project=project,
                request_id=request_id,
                session_digest=actor.session_digest,
                expected_total_bytes=expected_total_bytes,
                expected_digest=expected_digest,
                publisher_claim=publisher_claim,
                expires_at=now + timedelta(seconds=self._settings.upload_seconds),
                created_at=now,
            )
            audit = self._event(
                project,
                actor,
                "import.open",
                "import",
                session.id,
                "allowed",
                "SKILL_UPLOAD_OPENED",
                {"bytes": expected_total_bytes},
            )
            saved = await self._db(self._store.insert_session, session, audit)
            return session_view(saved) | {"chunk_bytes": budget.chunk_bytes}

        return await self._guarded(
            project,
            actor,
            "import.open",
            "import",
            None,
            self._idempotent(
                project,
                request_id,
                "import.open",
                [expected_total_bytes, expected_digest, publisher_claim, actor.session_digest],
                compute,
            ),
        )

    async def append_chunk(
        self,
        project: UUID,
        actor: Actor,
        session_id: UUID,
        request_id: UUID,
        offset: int,
        data_base64: str,
        expected_revision: int,
    ) -> Json:
        self._imports()

        async def compute() -> Json:
            session = await self._db(self._store.session, project, session_id)
            if session.session_digest != actor.session_digest and not actor.terminal:
                raise skill_error("denial", "SKILL_UPLOAD_SESSION_MISMATCH")
            if session.revision != expected_revision:
                raise skill_error("revision_conflict", "SKILL_UPLOAD_REVISION_CHANGED")
            if session.state != "open":
                raise skill_error("revision_conflict", "SKILL_UPLOAD_NOT_OPEN")
            if session.expires_at <= self._clock.now():
                await self._expire(project, actor, session)
                raise skill_error("stale_authority", "SKILL_UPLOAD_EXPIRED")
            try:
                data = base64.b64decode(data_base64.encode("ascii"), validate=True)
            except (binascii.Error, ValueError, UnicodeEncodeError):
                raise skill_error("invalid", "SKILL_CHUNK_ENCODING") from None
            if not data or len(data) > self._settings.budget.chunk_bytes:
                raise skill_error("exhausted_budget", "SKILL_CHUNK_SIZE")
            if offset != session.next_offset:
                raise skill_error(
                    "revision_conflict",
                    "SKILL_CHUNK_OVERLAP" if offset < session.next_offset else "SKILL_CHUNK_GAP",
                )
            if session.received_bytes + len(data) > session.expected_total_bytes:
                raise skill_error("exhausted_budget", "SKILL_CHUNK_EXCEEDS_TOTAL")
            if session.chunks + 1 > MAX_UPLOAD_CHUNKS:
                raise skill_error("exhausted_budget", "SKILL_TOO_MANY_CHUNKS")
            saved = await self._db(
                self._store.append_chunk, session, offset, data, self._clock.now()
            )
            return session_view(saved)

        return await self._guarded(
            project,
            actor,
            "import.chunk",
            "import",
            session_id,
            self._idempotent(
                project,
                request_id,
                "import.chunk",
                [
                    str(session_id),
                    offset,
                    hashlib.sha256(data_base64.encode()).hexdigest(),
                    expected_revision,
                ],
                compute,
            ),
        )

    async def _expire(self, project: UUID, actor: Actor, session: ImportSession) -> None:
        expired = session.model_copy(
            update={
                "state": "expired",
                "revision": session.revision + 1,
                "rejection_reason": "SKILL_UPLOAD_EXPIRED",
            }
        )
        audit = self._event(
            project,
            actor,
            "import.expire",
            "import",
            session.id,
            "recorded",
            "SKILL_UPLOAD_EXPIRED",
        )
        try:
            await self._db(self._store.settle_session, expired, session.revision, audit)
        except ExternalError:
            return

    async def commit_session(
        self,
        project: UUID,
        actor: Actor,
        session_id: UUID,
        request_id: UUID,
        expected_revision: int,
    ) -> Json:
        self._imports()

        async def compute() -> Json:
            session = await self._db(self._store.session, project, session_id)
            if session.session_digest != actor.session_digest and not actor.terminal:
                raise skill_error("denial", "SKILL_UPLOAD_SESSION_MISMATCH")
            if session.revision != expected_revision:
                raise skill_error("revision_conflict", "SKILL_UPLOAD_REVISION_CHANGED")
            if session.state != "open":
                raise skill_error("revision_conflict", "SKILL_UPLOAD_NOT_OPEN")
            if session.expires_at <= self._clock.now():
                await self._expire(project, actor, session)
                raise skill_error("stale_authority", "SKILL_UPLOAD_EXPIRED")
            if session.received_bytes != session.expected_total_bytes:
                raise skill_error("invalid", "SKILL_UPLOAD_INCOMPLETE")
            data = await self._db(
                self._store.chunks, project, session_id, session.expected_total_bytes
            )
            archive_digest = bytes_digest(data)
            if len(data) != session.expected_total_bytes or (
                archive_digest != session.expected_digest
            ):
                return await self._reject(
                    project, actor, session, "SKILL_UPLOAD_DIGEST_MISMATCH", archive_digest
                )
            with self._trace.operation(project, "skills.import"):
                try:
                    inspection = await asyncio.to_thread(self._inspector.inspect_zip, data)
                    version = await self._register(
                        project,
                        actor,
                        inspection,
                        "third_party",
                        Provenance(
                            origin="zip",
                            publisher_claim=session.publisher_claim,
                            verified_origin=False,
                            details={"archive_digest": archive_digest},
                            gaps=("ORIGIN_UNVERIFIED", "SIGNATURE_UNAVAILABLE"),
                        ),
                    )
                except ExternalError as error:
                    self._trace.record(code=_code(error.code), state="rejected")
                    return await self._reject(
                        project, actor, session, _code(error.code), archive_digest
                    )
                self._trace.record(
                    entries=len(version.files),
                    state="quarantined",
                    correlation=correlation(project, version.id),
                )
            committed = session.model_copy(
                update={
                    "state": "committed",
                    "committed_version": version.id,
                    "revision": session.revision + 1,
                }
            )
            audit = self._event(
                project,
                actor,
                "import.commit",
                "import",
                session.id,
                "allowed",
                "SKILL_UPLOAD_COMMITTED",
                {"archive_digest": archive_digest, "version": str(version.id)},
            )
            saved = await self._db(self._store.settle_session, committed, session.revision, audit)
            return session_view(saved) | {"version": version_view(version)}

        return await self._guarded(
            project,
            actor,
            "import.commit",
            "import",
            session_id,
            self._idempotent(
                project, request_id, "import.commit", [str(session_id), expected_revision], compute
            ),
        )

    async def _reject(
        self,
        project: UUID,
        actor: Actor,
        session: ImportSession,
        reason: str,
        archive_digest: str,
    ) -> Json:
        """A blocked import retains only its reason and digest (chunks are discarded)."""
        rejected = session.model_copy(
            update={
                "state": "rejected",
                "rejection_reason": reason,
                "rejection_digest": archive_digest,
                "revision": session.revision + 1,
            }
        )
        audit = self._event(
            project,
            actor,
            "import.reject",
            "import",
            session.id,
            "denied",
            reason,
            {"archive_digest": archive_digest},
        )
        saved = await self._db(self._store.settle_session, rejected, session.revision, audit)
        return session_view(saved)

    # ------------------------------------------------------------------ GitHub and project

    async def import_github(
        self,
        project: UUID,
        actor: Actor,
        request_id: UUID,
        root: str,
        attempts: Sequence[UUID],
        publisher_claim: str | None,
    ) -> Json:
        """Assemble a package from completed, operator-approved Stage 35 reads of one exact
        commit (one listing per directory and one read per file)."""
        self._imports()
        if not self._settings.external_enabled or self._external is None:
            raise skill_error("disabled", "EXTERNAL_DISABLED")
        external = self._external

        async def compute() -> Json:
            observations = [
                await external.github_observation(project, attempt) for attempt in attempts
            ]
            files = await asyncio.to_thread(self._inspector.github_files, observations, root)
            directory = root.strip("/").rsplit("/", 1)[-1]
            inspection = await asyncio.to_thread(
                self._inspector.inspect_files, files, root=directory, archive_digest=None
            )
            source = observations[0]
            version = await self._register(
                project,
                actor,
                inspection,
                "third_party",
                Provenance(
                    origin="github",
                    publisher_claim=publisher_claim,
                    verified_origin=True,
                    details={
                        "connection": str(source.connection),
                        "repository_digest": skill_digest(source.resource),
                        "commit": source.ref,
                        "reads": len(observations),
                    },
                    gaps=("SIGNATURE_UNAVAILABLE", "SCRIPT_MODE_BITS_UNAVAILABLE"),
                ),
                source_revision=source.ref,
            )
            return version_view(version)

        return await self._guarded(
            project,
            actor,
            "import.github",
            "import",
            None,
            self._idempotent(
                project,
                request_id,
                "import.github",
                [root, sorted(str(item) for item in attempts), publisher_claim],
                compute,
            ),
        )

    async def discover_project(
        self, project: UUID, actor: Actor, request_id: UUID, snapshot: UUID, directory: str
    ) -> Json:
        """Discover eligible package metadata in an explicitly selected snapshot directory.
        Project code is never executed; every package is quarantined until terminal approval."""
        self._imports()
        prefix = directory if directory.endswith("/") else directory + "/"

        async def compute() -> Json:
            budget = self._settings.budget
            listed: list[Json] = []
            after = ""
            while True:
                page, cursor = await asyncio.to_thread(
                    self._native.list_files, project, snapshot, prefix, after, 100
                )
                listed.extend(page)
                if len(listed) > budget.max_files * 8:
                    raise skill_error("exhausted_budget", "SKILL_PROJECT_DIRECTORY_TOO_LARGE")
                if not cursor:
                    break
                after = cursor
            groups: dict[str, list[Json]] = {}
            for item in listed:
                locator = str(item.get("locator", ""))
                rest = locator[len(prefix) :]
                if "/" not in rest:
                    continue
                groups.setdefault(rest.split("/", 1)[0], []).append(item)
            imported: list[Json] = []
            rejected: list[Json] = []
            for name, items in sorted(groups.items()):
                try:
                    if len(items) > budget.max_files:
                        raise skill_error("exhausted_budget", "SKILL_PACKAGE_TOO_MANY_FILES")
                    total = 0
                    files: list[RawFile] = []
                    for item in items:
                        locator = str(item["locator"])
                        size = item.get("size")
                        limit = budget.aggregate_bytes - total
                        if isinstance(size, int) and size > limit:
                            raise skill_error("exhausted_budget", "SKILL_PACKAGE_TOO_LARGE")
                        data = await asyncio.to_thread(
                            self._native.read_text, project, snapshot, locator, limit
                        )
                        total += len(data)
                        files.append(RawFile(locator[len(prefix) + len(name) + 1 :], data))
                    inspection = await asyncio.to_thread(
                        self._inspector.inspect_files, files, root=name, archive_digest=None
                    )
                    version = await self._register(
                        project,
                        actor,
                        inspection,
                        "project",
                        Provenance(
                            origin="project_snapshot",
                            publisher_claim=None,
                            verified_origin=True,
                            details={
                                "snapshot": str(snapshot),
                                "directory_digest": skill_digest(prefix),
                            },
                            gaps=("REPOSITORY_CHANGES_UNTRUSTED", "SCRIPT_MODE_BITS_UNAVAILABLE"),
                        ),
                        source_revision=str(snapshot),
                    )
                    imported.append(version_view(version))
                except ExternalError as error:
                    rejected.append(
                        {
                            "package_digest": skill_digest([str(snapshot), name]),
                            "reason": _code(error.code),
                        }
                    )
                    await self._deny(project, actor, "import.project", "import", None, error)
            return {"imported": imported, "rejected": rejected, "snapshot": str(snapshot)}

        return await self._guarded(
            project,
            actor,
            "import.project",
            "import",
            None,
            self._idempotent(
                project, request_id, "import.project", [str(snapshot), prefix], compute
            ),
        )

    # ------------------------------------------------------------------ discovery and review

    async def discover(self, project: UUID, actor: Actor, query: str | None, limit: int) -> Json:
        """Model-facing progressive discovery: trusted names and short descriptions only."""
        self._enabled()
        await self.ensure_builtins(project)
        with self._trace.operation(project, "skills.discover"):
            versions = await self._db(self._store.discoverable, project, min(limit, 100))
            items: list[JsonValue] = []
            for version in versions:
                reasons: list[JsonValue] = list(_matches(query, version))
                if query and not reasons:
                    continue
                items.append(version_view(version, model_facing=True) | {"matched": reasons})
            self._trace.record(entries=len(items), state="listed")
        await self._db(
            self._store.append_audit,
            self._event(
                project,
                actor,
                "discovery.list",
                "discovery",
                None,
                "recorded",
                "SKILL_DISCOVERY_LISTED",
                {"entries": len(items)},
            ),
        )
        return {"items": items, "selection_required": True}

    async def inventory(self, project: UUID, cursor: str | None, limit: int) -> Page:
        self._enabled()
        await self.ensure_builtins(project)
        return await self._db(self._store.list_versions, project, cursor, limit)

    async def version(self, project: UUID, version_id: UUID, file: str | None = None) -> Json:
        self._enabled()
        version = await self._db(self._store.version, project, version_id)
        events = await self._db(self._store.trust_events, project, version_id)
        dependents = await self._db(self._store.dependents, project, version_id)
        view = version_view(version) | {
            "trust_events": [event.model_dump(mode="json") for event in events],
            "dependents": [str(item) for item in dependents],
        }
        if file is not None:
            entry = next((item for item in version.files if item.path == file), None)
            if entry is None:
                raise skill_error("not_found", "SKILL_FILE_NOT_FOUND")
            data = await self._db(
                self._quarantine.read,
                project,
                version.artifact.key,
                file,
                self._settings.budget.per_blob_bytes,
            )
            if bytes_digest(data) != entry.digest:
                raise skill_error("stale_authority", "SKILL_ARTIFACT_INTEGRITY_FAILED")
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                text = None
            view["file"] = {
                "path": file,
                "role": entry.role,
                "inert": entry.role == "script",
                "untrusted": version.trust_status != "approved",
                "text": text,
                "bytes": len(data),
            }
        return view

    async def diff(self, project: UUID, version_id: UUID, against: UUID | None) -> Json:
        self._enabled()
        version = await self._db(self._store.version, project, version_id)
        baseline_id = against or version.previous_version
        baseline = (
            await self._db(self._store.version, project, baseline_id)
            if baseline_id is not None
            else None
        )
        if baseline is not None and baseline.package != version.package:
            raise skill_error("invalid", "SKILL_DIFF_DIFFERENT_PACKAGE")
        return diff_versions(baseline, version)

    async def audit(self, project: UUID, cursor: str | None, limit: int) -> Page:
        return await self._db(self._store.list_audit, project, cursor, limit)

    # ------------------------------------------------------------------ trust

    async def _closure_current(self, project: UUID, version: SkillVersion) -> None:
        """Every pinned dependency must still be approved with unchanged content."""
        for pin in version.dependencies:
            dependency = await self._db(self._store.version, project, pin.version)
            if dependency.trust_status != "approved":
                raise skill_error("stale_authority", "SKILL_DEPENDENCY_UNTRUSTED")
            if (
                dependency.content_digest != pin.content_digest
                or dependency.closure_digest != pin.closure_digest
            ):
                raise skill_error("stale_authority", "SKILL_DEPENDENCY_CHANGED")
            await self._closure_current(project, dependency)
        if closure_digest(version.content_digest, version.dependencies) != version.closure_digest:
            raise skill_error("stale_authority", "SKILL_CLOSURE_INTEGRITY_FAILED")

    async def trust(
        self,
        project: UUID,
        actor: Actor,
        version_id: UUID,
        request_id: UUID,
        decision: Literal["approved", "guidance_only", "rejected", "rolled_back"],
        closure: str,
        expected_revision: int,
        note: str | None,
    ) -> Json:
        """Terminal-only review of the full manifest, files, mapped procedure and dependency
        closure for the exact digest shown."""
        self._enabled()

        async def compute() -> Json:
            if not actor.terminal:
                raise skill_error("terminal_auth_required", "SKILL_TERMINAL_AUTH_REQUIRED")
            version = await self._db(self._store.version, project, version_id)
            if version.closure_digest != closure:
                raise skill_error("revision_conflict", "SKILL_DIGEST_MISMATCH")
            if version.revision != expected_revision:
                raise skill_error("revision_conflict", "SKILL_VERSION_REVISION_CHANGED")
            if version.source == "builtin":
                raise skill_error("denial", "SKILL_BUILTIN_RELEASE_TRUST")
            pointer: UUID | None | Literal["keep"] = "keep"
            updates: dict[str, object] = {"revision": version.revision + 1}
            if decision in {"approved", "guidance_only"}:
                if version.trust_status != "quarantined":
                    raise skill_error("revision_conflict", "SKILL_NOT_QUARANTINED")
                await self._closure_current(project, version)
                updates["trust_status"] = "approved"
                if decision == "guidance_only":
                    updates["guidance_only"] = True
                pointer = version.id
            elif decision == "rejected":
                if version.trust_status != "quarantined":
                    raise skill_error("revision_conflict", "SKILL_NOT_QUARANTINED")
                updates["trust_status"] = "rejected"
            else:
                events = await self._db(self._store.trust_events, project, version_id)
                if version.trust_status != "approved" or not any(
                    event.decision in {"approved", "guidance_only"}
                    and event.closure_digest == version.closure_digest
                    for event in events
                ):
                    raise skill_error("revision_conflict", "SKILL_ROLLBACK_NOT_APPROVED")
                await self._closure_current(project, version)
                pointer = version.id
            updated = version.model_copy(update=updates)
            event = TrustEvent(
                id=uuid4(),
                project=project,
                version=version.id,
                decision=decision,
                closure_digest=version.closure_digest,
                previous_status=version.trust_status,
                actor=actor.name,
                auth_channel="terminal",
                note=note,
                at=self._clock.now(),
            )
            audit = self._event(
                project,
                actor,
                "trust." + decision,
                "trust",
                version.id,
                "allowed",
                "SKILL_TRUST_" + decision.upper(),
                {"closure_digest": version.closure_digest},
            )
            with self._trace.operation(project, "skills.trust"):
                saved = await self._db(
                    self._store.record_trust, updated, expected_revision, event, pointer, audit
                )
                self._trace.record(
                    state=_trust_label(decision), correlation=correlation(project, version.id)
                )
            return version_view(saved)

        return await self._guarded(
            project,
            actor,
            "trust." + decision,
            "trust",
            version_id,
            self._idempotent(
                project,
                request_id,
                "trust",
                [str(version_id), decision, closure, expected_revision, note],
                compute,
            ),
        )

    async def revoke(
        self,
        project: UUID,
        actor: Actor,
        version_id: UUID,
        request_id: UUID,
        closure: str,
        expected_revision: int,
        note: str | None,
    ) -> Json:
        """Stops new steps of every run pinned to this version or depending on it. Settlement
        of an in-flight step is preserved. There is no automatic fallback version."""
        self._enabled()

        async def compute() -> Json:
            if not actor.terminal:
                raise skill_error("terminal_auth_required", "SKILL_TERMINAL_AUTH_REQUIRED")
            version = await self._db(self._store.version, project, version_id)
            if version.closure_digest != closure:
                raise skill_error("revision_conflict", "SKILL_DIGEST_MISMATCH")
            if version.revision != expected_revision:
                raise skill_error("revision_conflict", "SKILL_VERSION_REVISION_CHANGED")
            if version.trust_status != "approved":
                raise skill_error("revision_conflict", "SKILL_NOT_APPROVED")
            package = await self._db(self._store.package, project, version.package)
            updated = version.model_copy(
                update={"trust_status": "revoked", "revision": version.revision + 1}
            )
            decision: TrustDecision = "revoked"
            event = TrustEvent(
                id=uuid4(),
                project=project,
                version=version.id,
                decision=decision,
                closure_digest=version.closure_digest,
                previous_status=version.trust_status,
                actor=actor.name,
                auth_channel="terminal",
                note=note,
                at=self._clock.now(),
            )
            dependents = await self._db(self._store.dependents, project, version_id)
            audit = self._event(
                project,
                actor,
                "trust.revoked",
                "trust",
                version.id,
                "allowed",
                "SKILL_TRUST_REVOKED",
                {"closure_digest": version.closure_digest, "dependents": len(dependents)},
            )
            pointer: UUID | None | Literal["keep"] = (
                None if package.current_version == version.id else "keep"
            )
            saved = await self._db(
                self._store.record_trust, updated, expected_revision, event, pointer, audit
            )
            return version_view(saved) | {
                "invalidated_dependents": [str(item) for item in dependents]
            }

        return await self._guarded(
            project,
            actor,
            "trust.revoked",
            "trust",
            version_id,
            self._idempotent(
                project,
                request_id,
                "revoke",
                [str(version_id), closure, expected_revision, note],
                compute,
            ),
        )

    # ------------------------------------------------------------------ runs

    async def _resolver(
        self, project: UUID, root: SkillVersion
    ) -> dict[tuple[UUID, str], SkillVersion]:
        """Load every pinned dependency (recursively) after checking it is still trusted."""
        resolved: dict[tuple[UUID, str], SkillVersion] = {}

        async def load(version: SkillVersion) -> None:
            for pin in version.dependencies:
                dependency = await self._db(self._store.version, project, pin.version)
                if dependency.trust_status != "approved" or dependency.guidance_only:
                    raise skill_error("stale_authority", "SKILL_DEPENDENCY_UNTRUSTED")
                if dependency.content_digest != pin.content_digest:
                    raise skill_error("stale_authority", "SKILL_DEPENDENCY_CHANGED")
                resolved[(version.id, pin.alias)] = dependency
                await load(dependency)

        await load(root)
        return resolved

    async def _expansion(self, project: UUID, version: SkillVersion) -> Expansion:
        await self._closure_current(project, version)
        resolved = await self._resolver(project, version)

        def resolver(owner: SkillVersion, alias: str) -> SkillVersion:
            found = resolved.get((owner.id, alias))
            if found is None:
                raise skill_error("invalid", "SKILL_DEPENDENCY_UNRESOLVED")
            return found

        return expand(version, resolver)

    def _inputs(
        self, manifest: SkillManifest, inputs: Json, snapshot: UUID, snapshots: tuple[UUID, ...]
    ) -> Json:
        specs = {item.name: item for item in manifest.inputs}
        if set(inputs) - set(specs):
            raise skill_error("invalid", "SKILL_INPUT_UNKNOWN")
        result: Json = {}
        for name, spec in specs.items():
            if name not in inputs:
                if spec.required:
                    raise skill_error("invalid", "SKILL_INPUT_REQUIRED")
                if spec.default is not None:
                    result[name] = spec.default
                continue
            result[name] = _typed_input(spec, inputs[name], snapshot, snapshots)
        return result

    async def create_run(
        self,
        project: UUID,
        actor: Actor,
        request_id: UUID,
        version_id: UUID,
        closure: str,
        snapshot: UUID,
        snapshots: tuple[UUID, ...],
        inputs: Json,
        plan: tuple[UUID, UUID, str] | None,
    ) -> Json:
        """Expand and compile the procedure, show unavailable operations and persist a
        ``ready`` run. Nothing executes until ``advance``."""
        self._enabled()

        async def compute() -> Json:
            await self.ensure_builtins(project)
            version = await self._db(self._store.version, project, version_id)
            if version.closure_digest != closure:
                raise skill_error("revision_conflict", "SKILL_DIGEST_MISMATCH")
            if version.trust_status != "approved":
                raise skill_error("denial", "SKILL_VERSION_UNTRUSTED")
            if version.guidance_only or version.manifest is None or version.unsupported_steps:
                raise skill_error("unsupported_contract", "SKILL_GUIDANCE_ONLY")
            if len(set(snapshots)) != len(snapshots) or snapshot in snapshots:
                raise skill_error("invalid", "SKILL_SNAPSHOTS_INVALID")
            with self._trace.operation(project, "skills.run"):
                expansion = await self._expansion(project, version)
                resolved_inputs = self._inputs(version.manifest, inputs, snapshot, snapshots)
                steps: list[ExpandedStep] = []
                for step in expansion.steps:
                    available, reason = self._availability(step.operation)
                    steps.append(
                        step.model_copy(
                            update={"available": available, "unavailable_reason": reason}
                        )
                    )
                loaded = await self._instructions_bytes(project, expansion)
                if loaded > expansion.budget.max_loaded_text_bytes:
                    raise skill_error("exhausted_budget", "SKILL_LOADED_TEXT_EXCEEDED")
                authority = await self._authority(project, snapshot, snapshots)
                base: tuple[VerificationObligation, ...] = ()
                plan_binding: PlanBinding | None = None
                if plan is not None:
                    plan_binding, base = await self._db(
                        self._links.plan_obligations, project, plan[0], plan[1], plan[2]
                    )
                additions = tuple(item[2] for item in expansion.obligation_specs)
                obligations = compile_additive(base, additions)
                now = self._clock.now()
                run_id = uuid4()
                run = SkillRun(
                    id=run_id,
                    project=project,
                    request_id=request_id,
                    version=version.id,
                    package=version.package,
                    qualified_name=version.qualified_name,
                    content_digest=version.content_digest,
                    closure_digest=version.closure_digest,
                    pinned_versions=tuple(item.id for item in expansion.versions),
                    snapshot=snapshot,
                    snapshots=snapshots,
                    authority_digest=authority,
                    inputs=resolved_inputs,
                    plan=plan_binding,
                    base_obligations=base,
                    obligations=obligations,
                    obligation_steps=expansion.obligation_steps,
                    budget=expansion.budget,
                    usage=RunUsage(loaded_text_bytes=loaded),
                    deadline_epoch=self._clock.epoch() + expansion.budget.max_seconds,
                    correlation_id=correlation(project, run_id),
                    session_digest=actor.session_digest,
                    created_at=now,
                    updated_at=now,
                )
                records = [
                    SkillRunStep(
                        project=project, run=run_id, ordinal=step.ordinal, spec=step, updated_at=now
                    )
                    for step in steps
                ]
                audit = self._event(
                    project,
                    actor,
                    "run.create",
                    "run",
                    run_id,
                    "allowed",
                    "SKILL_RUN_CREATED",
                    {
                        "closure_digest": version.closure_digest,
                        "steps": len(records),
                        "unavailable": sum(1 for step in steps if not step.available),
                    },
                )
                saved = await self._db(self._store.insert_run, run, records, audit)
                self._trace.record(
                    entries=len(records), state="ready", correlation=saved.correlation_id
                )
            return self._run_view(saved, records, expansion)

        return await self._guarded(
            project,
            actor,
            "run.create",
            "run",
            None,
            self._idempotent(
                project,
                request_id,
                "run.create",
                [
                    str(version_id),
                    closure,
                    str(snapshot),
                    [str(item) for item in snapshots],
                    inputs,
                    [str(plan[0]), str(plan[1]), plan[2]] if plan else None,
                ],
                compute,
            ),
        )

    async def _instructions_bytes(self, project: UUID, expansion: Expansion) -> int:
        """Instructions are loaded only for the selected procedure and its pins, verified
        against the same trust digest. Returns the loaded byte count."""
        total = 0
        for version in expansion.versions:
            entry = next(item for item in version.files if item.path == INSTRUCTIONS_FILE)
            data = await self._db(
                self._quarantine.read,
                project,
                version.artifact.key,
                INSTRUCTIONS_FILE,
                self._settings.budget.per_blob_bytes,
            )
            if bytes_digest(data) != entry.digest:
                raise skill_error("stale_authority", "SKILL_ARTIFACT_INTEGRITY_FAILED")
            total += len(data)
        return total

    async def _authority(self, project: UUID, snapshot: UUID, snapshots: tuple[UUID, ...]) -> str:
        values: list[JsonValue] = []
        for item in (snapshot, *snapshots):
            values.append(await asyncio.to_thread(self._native.authority, project, item))
        return skill_digest(values, domain="skill-authority.v1")

    async def run(self, project: UUID, run_id: UUID) -> Json:
        self._enabled()
        run, steps = await self._load(project, run_id)
        if any(self._abandoned(run, step) for step in steps):
            try:
                run, steps = await self._recover(run, steps)
            except ExternalError as error:
                if error.kind not in {"revision_conflict", "duplicate_intent"}:
                    raise
                run, steps = await self._load(project, run_id)
        return self._run_view(run, steps)

    async def _load(self, project: UUID, run_id: UUID) -> tuple[SkillRun, list[SkillRunStep]]:
        """One consistent pair: every step change also moves the run's revision."""
        for _attempt in range(_CLOSE_ATTEMPTS):
            run = await self._db(self._store.run, project, run_id)
            steps = await self._db(self._store.steps, project, run_id)
            if (await self._db(self._store.run, project, run_id)).revision == run.revision:
                return run, steps
        raise skill_error("revision_conflict", "SKILL_RUN_REVISION_CHANGED")

    async def runs(self, project: UUID, cursor: str | None, limit: int) -> Page:
        self._enabled()
        return await self._db(self._store.list_runs, project, cursor, limit)

    def _run_view(
        self, run: SkillRun, steps: Sequence[SkillRunStep], expansion: Expansion | None = None
    ) -> Json:
        data: Json = run.model_dump(mode="json", exclude={"session_digest"})
        remaining = max(0.0, run.deadline_epoch - self._clock.epoch())
        view: Json = data | {
            "steps": [step.model_dump(mode="json") for step in steps],
            "unavailable_operations": sorted(
                {step.spec.operation for step in steps if not step.spec.available}
            ),
            "pending_decisions": [
                {"ordinal": step.ordinal, "name": step.spec.name, "waiting": step.waiting}
                for step in steps
                if step.status == "waiting_approval"
            ],
            "time_remaining_seconds": int(remaining),
            "completion": run.state,
            "verification": run.verification_outcome,
        }
        if expansion is not None:
            view["stop_conditions"] = [
                item.model_dump(mode="json") for item in expansion.stop_conditions
            ]
        return view

    # ------------------------------------------------------------------ advance

    async def _recheck(self, run: SkillRun) -> str | None:
        """Trust, revocation, policy and input authority, reread on every resume."""
        if not self._settings.enabled:
            return "SKILLS_DISABLED"
        for version_id in run.pinned_versions:
            try:
                version = await self._db(self._store.version, run.project, version_id)
            except ExternalError:
                return "SKILL_VERSION_UNAVAILABLE"
            if version.trust_status == "revoked":
                return "SKILL_VERSION_REVOKED"
            if version.trust_status != "approved":
                return "SKILL_VERSION_UNTRUSTED"
        root = await self._db(self._store.version, run.project, run.version)
        if root.closure_digest != run.closure_digest:
            return "SKILL_CLOSURE_CHANGED"
        try:
            await self._closure_current(run.project, root)
        except ExternalError as error:
            return _code(error.code)
        if self._clock.epoch() >= run.deadline_epoch:
            return "SKILL_RUN_DEADLINE"
        try:
            authority = await self._authority(run.project, run.snapshot, run.snapshots)
        except Exception:
            return "SKILL_INPUT_AUTHORITY_UNAVAILABLE"
        if authority != run.authority_digest:
            return "SKILL_INPUT_CHANGED"
        if run.plan is not None:
            try:
                binding, base = await self._db(
                    self._links.plan_obligations,
                    run.project,
                    run.plan.plan,
                    run.plan.revision,
                    run.plan.strategy,
                )
            except ExternalError:
                return "SKILL_PLAN_UNAVAILABLE"
            if binding.revision_digest != run.plan.revision_digest or base != run.base_obligations:
                return "SKILL_PLAN_CHANGED"
        return None

    async def _transition(
        self,
        run: SkillRun,
        step: SkillRunStep,
        expected: tuple[StepStatus, ...],
        updates: dict[str, object],
        run_updates: Callable[[SkillRun], dict[str, object]] | None = None,
        audit: SkillAuditEvent | None = None,
        trusted: tuple[UUID, ...] = (),
    ) -> tuple[SkillRun, SkillRunStep]:
        """CAS one step on its generation and the run on its revision. A concurrent run
        revision change (for example a cancel) is retried against the fresh run; a step
        generation change is always a conflict."""
        changed = step.model_copy(
            update=updates | {"generation": step.generation + 1, "updated_at": self._clock.now()}
        )
        current = run
        for _attempt in range(4):
            extra = run_updates(current) if run_updates else {}
            next_run = current.model_copy(
                update=extra | {"revision": current.revision + 1, "updated_at": self._clock.now()}
            )
            try:
                return await self._db(
                    self._store.transition_step,
                    changed,
                    step.generation,
                    expected,
                    next_run,
                    current.revision,
                    audit,
                    trusted,
                )
            except ExternalError as error:
                if error.code != "SKILL_RUN_REVISION_CHANGED":
                    raise
                current = await self._db(self._store.run, run.project, run.id)
        raise skill_error("revision_conflict", "SKILL_RUN_REVISION_CHANGED")

    async def advance(
        self,
        project: UUID,
        actor: Actor,
        run_id: UUID,
        request_id: UUID,
        expected_revision: int,
        link: StepLink | None,
    ) -> Json:
        """Advance at most one ready step (or resume one paused step with ``link``)."""
        self._enabled()

        async def compute() -> Json:
            with self._trace.operation(project, "skills.advance"):
                return await self._advance(project, actor, run_id, expected_revision, link)

        return await self._guarded(
            project,
            actor,
            "run.advance",
            "run",
            run_id,
            self._idempotent(
                project,
                request_id,
                "run.advance",
                [str(run_id), expected_revision, link.model_dump(mode="json") if link else None],
                compute,
            ),
        )

    async def _advance(
        self,
        project: UUID,
        actor: Actor,
        run_id: UUID,
        expected_revision: int,
        link: StepLink | None,
    ) -> Json:
        run, steps = await self._load(project, run_id)
        if run.revision != expected_revision:
            raise skill_error("revision_conflict", "SKILL_RUN_REVISION_CHANGED")
        if run.state in TERMINAL_RUN_STATES:
            raise skill_error("revision_conflict", "SKILL_RUN_TERMINAL")
        run, steps = await self._recover(run, steps)
        fence = await self._recheck(run)
        if fence is not None:
            run, steps = await self._fence(actor, run, steps, fence)
            self._trace.record(state="blocked", code=fence, correlation=run.correlation_id)
            return self._run_view(run, steps)
        run, steps = await self._propagate(run, steps)
        by_ordinal = {step.ordinal: step for step in steps}
        target: SkillRunStep | None = None
        if link is not None:
            target = by_ordinal.get(link.ordinal)
            if target is None or target.status != "waiting_approval":
                raise skill_error("revision_conflict", "SKILL_STEP_NOT_WAITING")
        else:
            target = next((step for step in steps if self._ready(step, by_ordinal)), None)
        if target is None:
            if any(step.status == "dispatching" for step in steps):
                raise skill_error("duplicate_intent", "SKILL_STEP_IN_FLIGHT")
            if any(step.status == "waiting_approval" for step in steps):
                if run.state != "waiting_approval":
                    run = await self._db(
                        self._store.update_run,
                        run.model_copy(
                            update={
                                "state": "waiting_approval",
                                "revision": run.revision + 1,
                                "updated_at": self._clock.now(),
                            }
                        ),
                        run.revision,
                        None,
                    )
                return self._run_view(run, steps)
            run = await self._finalize(actor, run, steps)
            return self._run_view(run, steps)
        try:
            run, _settled = await self._execute(actor, run, target, by_ordinal, link)
        except ExternalError as error:
            if error.code not in _REVOKED_CODES:
                raise
            run, steps = await self._load(project, run_id)
            if run.state in TERMINAL_RUN_STATES:
                raise skill_error("revision_conflict", "SKILL_RUN_TERMINAL") from None
            run, steps = await self._fence(actor, run, steps, error.code)
            return self._run_view(run, steps)
        run, steps = await self._load(project, run_id)
        if run.state in TERMINAL_RUN_STATES:
            # Cancelled or fenced while the step was in flight: keep its settlement visible
            # in the result without admitting anything further.
            run = await self._finalize(actor, run, steps, forced=run.state, code=run.code)
            return self._run_view(run, steps)
        run, steps = await self._propagate(run, steps)
        if all(step.status in SETTLED_STEPS for step in steps):
            run = await self._finalize(actor, run, steps)
        elif run.state not in TERMINAL_RUN_STATES:
            state: RunState = (
                "waiting_approval"
                if any(step.status == "waiting_approval" for step in steps)
                and not any(self._ready(step, {s.ordinal: s for s in steps}) for step in steps)
                else "ready"
            )
            if state != run.state:
                run = await self._db(
                    self._store.update_run,
                    run.model_copy(
                        update={
                            "state": state,
                            "revision": run.revision + 1,
                            "updated_at": self._clock.now(),
                        }
                    ),
                    run.revision,
                    None,
                )
        self._trace.record(
            state=run.state, correlation=run.correlation_id, entries=run.usage.steps_executed
        )
        return self._run_view(run, steps)

    @staticmethod
    def _ready(step: SkillRunStep, by_ordinal: Mapping[int, SkillRunStep]) -> bool:
        if step.status != "pending":
            return False
        return all(
            by_ordinal[need].status in {"satisfied", "failed", "unavailable"}
            and _need_ok(step, by_ordinal[need])
            for need in step.spec.needs
        )

    def _abandoned(self, run: SkillRun, step: SkillRunStep) -> bool:
        """A dispatch this process does not own and whose deadline is well past."""
        return (
            step.status == "dispatching"
            and (run.id, step.ordinal) not in self._inflight
            and self._clock.epoch() >= (step.dispatch_deadline or 0) + _DISPATCH_GRACE_SECONDS
        )

    async def _recover(
        self, run: SkillRun, steps: list[SkillRunStep]
    ) -> tuple[SkillRun, list[SkillRunStep]]:
        """Settle a dispatch whose owner is gone. Its outcome is unknown, so the step is not
        executed again; it settles ``unavailable`` and missing evidence propagates."""
        result: list[SkillRunStep] = []
        recovered = False
        for step in steps:
            if step.status == "dispatching":
                if not self._abandoned(run, step):
                    raise skill_error("duplicate_intent", "SKILL_STEP_IN_FLIGHT")
                run, step = await self._transition(
                    run,
                    step,
                    ("dispatching",),
                    {
                        "status": "unavailable",
                        "outcome": "unavailable",
                        "code": "SKILL_STEP_OUTCOME_UNKNOWN",
                        "dispatch_deadline": None,
                        "waiting": None,
                    },
                    lambda current: {
                        "pending_native_request_id": None,
                        "state": "ready" if current.state == "running" else current.state,
                    },
                    self._event(
                        run.project,
                        None,
                        "step.recover",
                        "step",
                        run.id,
                        "recorded",
                        "SKILL_STEP_OUTCOME_UNKNOWN",
                        {"ordinal": step.ordinal},
                    ),
                )
                recovered = True
            result.append(step)
        if recovered and run.state in TERMINAL_RUN_STATES:
            run = await self._finalize(None, run, result, forced=run.state, code=run.code)
        return run, result

    async def _fence(
        self, actor: Actor, run: SkillRun, steps: list[SkillRunStep], code: str
    ) -> tuple[SkillRun, list[SkillRunStep]]:
        """Stop new admissions. Settled steps keep their records; any in-flight dispatch is
        left to settle through its own compare-and-set."""
        return await self._close(actor, run, steps, "blocked", "blocked", code, code)

    async def _close(
        self,
        actor: Actor,
        run: SkillRun,
        steps: list[SkillRunStep],
        state: RunState,
        status: StepStatus,
        step_code: str,
        run_code: str | None,
    ) -> tuple[SkillRun, list[SkillRunStep]]:
        """Close every open step and the run in one transaction. A step settled or admitted
        meanwhile is read again and kept, so the run is never closed by halves."""
        for _attempt in range(_CLOSE_ATTEMPTS):
            now = self._clock.now()
            closing = {
                step.ordinal: step.model_copy(
                    update={
                        "status": status,
                        "code": step_code,
                        "generation": step.generation + 1,
                        "updated_at": now,
                    }
                )
                for step in steps
                if step.status in _OPEN_STEPS
            }
            closed = [closing.get(step.ordinal, step) for step in steps]
            finished, audit = await self._finished(actor, run, closed, state, run_code)
            try:
                await self._db(
                    self._store.close_run, finished, run.revision, list(closing.values()), audit
                )
                return finished, closed
            except ExternalError as error:
                if error.kind != "revision_conflict":
                    raise
            run, steps = await self._load(run.project, run.id)
            if run.state in TERMINAL_RUN_STATES:
                raise skill_error("revision_conflict", "SKILL_RUN_TERMINAL")
        raise skill_error("revision_conflict", "SKILL_RUN_REVISION_CHANGED")

    async def _propagate(
        self, run: SkillRun, steps: list[SkillRunStep]
    ) -> tuple[SkillRun, list[SkillRunStep]]:
        """Bookkeeping only (no execution): resolve branches not taken and propagate missing
        prerequisites as ``blocked``."""
        current = {step.ordinal: step for step in steps}
        for ordinal in sorted(current):
            step = current[ordinal]
            if step.status != "pending" or not step.spec.needs:
                continue
            needs = [current[need] for need in step.spec.needs]
            if not all(need.status in SETTLED_STEPS for need in needs):
                continue
            status: StepStatus | None = None
            code: str | None = None
            when = step.spec.when
            if when is not None:
                condition = current[when[0]]
                if condition.outcome is None:
                    status, code = "blocked", "SKILL_BRANCH_UNDETERMINED"
                elif condition.outcome not in when[1]:
                    status, code = "not_taken", "SKILL_BRANCH_NOT_TAKEN"
            if status is None:
                if any(need.status == "not_taken" for need in needs):
                    status, code = "not_taken", "SKILL_BRANCH_NOT_TAKEN"
                elif any(not _need_ok(step, need) for need in needs):
                    status, code = "blocked", "SKILL_PREREQUISITE_MISSING"
            if status is not None:
                run, current[ordinal] = await self._transition(
                    run, step, ("pending",), {"status": status, "code": code}
                )
        return run, [current[key] for key in sorted(current)]

    async def _execute(
        self,
        actor: Actor,
        run: SkillRun,
        step: SkillRunStep,
        by_ordinal: Mapping[int, SkillRunStep],
        link: StepLink | None,
    ) -> tuple[SkillRun, SkillRunStep]:
        spec = step.spec
        definition = operation(spec.operation)
        budget, usage = run.budget, run.usage
        if step.status == "pending":
            failure: str | None = None
            if usage.steps_executed >= budget.max_steps:
                failure = "SKILL_STEP_BUDGET_EXHAUSTED"
            elif definition.remote_observation and usage.provider_calls >= (
                budget.max_provider_calls
            ):
                failure = "SKILL_PROVIDER_CALL_BUDGET_EXHAUSTED"
            elif not spec.available:
                failure = spec.unavailable_reason or "SKILL_OPERATION_UNAVAILABLE"
            else:
                available, reason = self._availability(definition.id)
                if not available:
                    failure = reason or "SKILL_OPERATION_UNAVAILABLE"
            if failure is not None:
                return await self._settle_without_dispatch(run, step, ("pending",), failure)
        try:
            arguments = _arguments(spec, run.inputs, by_ordinal)
        except ExternalError as error:
            return await self._settle_without_dispatch(run, step, (step.status,), error.code)
        if definition.kind in {"link", "confirm"}:
            return await self._link_step(actor, run, step, by_ordinal, link)
        if definition.kind == "reference":
            return await self._reference_step(run, step, arguments)
        return await self._native_step(run, step, arguments)

    async def _settle_without_dispatch(
        self, run: SkillRun, step: SkillRunStep, expected: tuple[StepStatus, ...], code: str
    ) -> tuple[SkillRun, SkillRunStep]:
        return await self._transition(
            run,
            step,
            expected,
            {"status": "unavailable", "outcome": "unavailable", "code": _code(code)},
            lambda current: {
                "usage": current.usage.model_copy(
                    update={"steps_executed": current.usage.steps_executed + 1}
                )
            },
        )

    async def _dispatching(
        self,
        run: SkillRun,
        step: SkillRunStep,
        expected: tuple[StepStatus, ...],
        inputs: Json,
        seconds: float,
    ) -> tuple[SkillRun, SkillRunStep, UUID]:
        """Persist the pending native request ID before any dispatch. The same transaction
        requires the run to be open and every pinned version to be approved still."""
        request = uuid4()

        def admitted(current: SkillRun) -> dict[str, object]:
            if current.state in TERMINAL_RUN_STATES:
                raise skill_error("revision_conflict", "SKILL_RUN_TERMINAL")
            return {"state": "running", "pending_native_request_id": request}

        run, step = await self._transition(
            run,
            step,
            expected,
            {
                "status": "dispatching",
                "pending_native_request_id": request,
                "inputs": inputs,
                "dispatch_deadline": self._clock.epoch() + seconds,
            },
            admitted,
            self._event(
                run.project,
                None,
                "step.admit",
                "step",
                run.id,
                "allowed",
                "SKILL_STEP_ADMITTED",
                {"ordinal": step.ordinal, "operation": step.spec.operation},
            ),
            tuple(sorted({run.version, *run.pinned_versions})),
        )
        return run, step, request

    async def _perform(
        self,
        run: SkillRun,
        step: SkillRunStep,
        request: UUID,
        work: Callable[[], Awaitable[_Observation]],
        deadline_code: str = "SKILL_STEP_DEADLINE",
    ) -> tuple[SkillRun, SkillRunStep]:
        """Run the work of an admitted step once and settle whatever happens to it. Only a
        dead process or an unreachable database leaves the step to be recovered later."""
        key = (run.id, step.ordinal)
        self._inflight.add(key)
        started = time.monotonic()

        async def settle(done: _Observation) -> tuple[SkillRun, SkillRunStep]:
            return await self._settle(
                run,
                step,
                {"attempt_ref": str(request), "waiting": None} | done.updates,
                evidence=done.evidence,
                loaded=done.loaded,
                provider=done.provider,
                elapsed=time.monotonic() - started,
            )

        try:
            try:
                done = await work()
            except TimeoutError:
                done = _unavailable(deadline_code)
            except ExternalError as error:
                done = _unavailable(error.code)
            except asyncio.CancelledError:
                await asyncio.shield(settle(_unavailable("SKILL_STEP_INTERRUPTED")))
                raise
            except Exception:
                done = _unavailable("SKILL_STEP_FAULT")
            return await settle(done)
        finally:
            self._inflight.discard(key)

    async def _settle(
        self,
        run: SkillRun,
        step: SkillRunStep,
        updates: dict[str, object],
        *,
        evidence: int = 0,
        loaded: int = 0,
        provider: int = 0,
        elapsed: float = 0.0,
    ) -> tuple[SkillRun, SkillRunStep]:
        def run_updates(current: SkillRun) -> dict[str, object]:
            values: dict[str, object] = {
                "usage": current.usage.model_copy(
                    update={
                        "steps_executed": current.usage.steps_executed + 1,
                        "evidence_bytes": current.usage.evidence_bytes + evidence,
                        "loaded_text_bytes": current.usage.loaded_text_bytes + loaded,
                        "provider_calls": current.usage.provider_calls + provider,
                        "active_seconds": current.usage.active_seconds + elapsed,
                    }
                ),
                "pending_native_request_id": None,
            }
            if current.state == "running":
                values["state"] = "ready"
            return values

        return await self._transition(
            run,
            step,
            ("dispatching",),
            updates
            | {"dispatch_deadline": None, "evidence_bytes": evidence, "bytes_loaded": loaded},
            run_updates,
            self._event(
                run.project,
                None,
                "step.settle",
                "step",
                run.id,
                "recorded",
                "SKILL_STEP_" + str(updates.get("status", "settled")).upper(),
                {"ordinal": step.ordinal},
            ),
        )

    async def _native_step(
        self, run: SkillRun, step: SkillRunStep, arguments: Json
    ) -> tuple[SkillRun, SkillRunStep]:
        spec = step.spec
        definition = operation(spec.operation)
        assert definition.tool is not None
        remaining = run.deadline_epoch - self._clock.epoch()
        seconds = max(1.0, min(_STEP_SECONDS, remaining))
        admitted = (run.snapshot, *run.snapshots)
        selected = arguments.pop(SNAPSHOT_ARGUMENT, None)
        try:
            scope = UUID(str(selected)) if selected is not None else run.snapshot
        except ValueError:
            scope = None
        if scope is None or scope not in admitted:
            return await self._settle_without_dispatch(
                run, step, ("pending",), "SKILL_SNAPSHOT_NOT_ADMITTED"
            )
        others = tuple(item for item in admitted if item != scope)
        payload: Json = dict(definition.fixed) | arguments
        run, step, request = await self._dispatching(
            run, step, ("pending",), payload | {SNAPSHOT_ARGUMENT: str(scope)}, seconds
        )
        tool = definition.tool

        async def work() -> _Observation:
            result = await asyncio.wait_for(
                asyncio.to_thread(
                    self._native.invoke,
                    run.project,
                    scope,
                    others,
                    tool,
                    payload,
                    run=run.id,
                    fence=step.generation,
                    checkpoint=step.ordinal,
                    seconds=seconds,
                ),
                timeout=seconds + 5,
            )
            receipt = result.receipt
            outcome: NativeOutcome = "unavailable"
            code = receipt.code
            output: Json | None = None
            size = 0
            if receipt.outcome == "completed" and result.data is not None:
                missing = [name for name in spec.expected_outputs if name not in result.data]
                size = len(canonical(result.data))
                if missing:
                    code = "SKILL_EXPECTED_OUTPUT_MISSING"
                elif run.usage.evidence_bytes + size > run.budget.max_evidence_bytes:
                    code = "SKILL_EVIDENCE_BUDGET_EXHAUSTED"
                else:
                    outcome, output = "satisfied", result.data
            return _Observation(
                {
                    "status": outcome,
                    "outcome": outcome,
                    "code": _code(code) if code else None,
                    "attempt_ref": str(
                        receipt.attempt_id or receipt.producing_attempt_id or request
                    ),
                    "result_ref": str(receipt.invocation_id),
                    "output_digest": receipt.result_digest,
                    "output": output,
                    "gaps": tuple(receipt.gaps),
                },
                evidence=size if output is not None else 0,
            )

        return await self._perform(run, step, request, work)

    async def _reference_step(
        self, run: SkillRun, step: SkillRunStep, arguments: Json
    ) -> tuple[SkillRun, SkillRunStep]:
        """Load one referenced file under the same trust digest; log reference ID and bytes."""
        path = arguments.get("path")
        origin = step.spec.origin
        version = next(
            (
                item
                for item in [
                    await self._db(self._store.version, run.project, ident)
                    for ident in run.pinned_versions
                ]
                if f"{item.namespace}/{item.name}@{item.version}" == origin
            ),
            None,
        )
        if (
            not isinstance(path, str)
            or version is None
            or version.manifest is None
            or path not in version.manifest.references
        ):
            return await self._settle_without_dispatch(
                run, step, ("pending",), "SKILL_REFERENCE_NOT_DECLARED"
            )
        entry = next((item for item in version.files if item.path == path), None)
        remaining = run.budget.max_loaded_text_bytes - run.usage.loaded_text_bytes
        if entry is None or entry.size > remaining:
            return await self._settle_without_dispatch(
                run, step, ("pending",), "SKILL_LOADED_TEXT_EXCEEDED"
            )
        run, step, request = await self._dispatching(run, step, ("pending",), {"path": path}, 10)
        reference = f"{version.id}:{entry.digest[:16]}"

        async def work() -> _Observation:
            data = await self._db(
                self._quarantine.read, run.project, version.artifact.key, path, remaining
            )
            if bytes_digest(data) != entry.digest:
                return _unavailable("SKILL_ARTIFACT_INTEGRITY_FAILED")
            return _Observation(
                {
                    "status": "satisfied",
                    "outcome": "satisfied",
                    "result_ref": reference,
                    "output_digest": entry.digest,
                    "output": {
                        "path": path,
                        "digest": entry.digest,
                        "bytes": len(data),
                        "text": data.decode("utf-8"),
                        "untrusted_package_text": True,
                    },
                    "loaded_ref_ids": (reference,),
                },
                loaded=len(data),
            )

        return await self._perform(run, step, request, work)

    async def _link_step(
        self,
        actor: Actor,
        run: SkillRun,
        step: SkillRunStep,
        by_ordinal: Mapping[int, SkillRunStep],
        link: StepLink | None,
    ) -> tuple[SkillRun, SkillRunStep]:
        definition = operation(step.spec.operation)
        kind = definition.link or "disclosure"
        disclosure = _disclosure_digest(run, by_ordinal)
        if link is None:
            if step.status == "waiting_approval":
                return run, step
            waiting: Json = {
                "kind": kind,
                "operation": definition.id,
                "description": definition.description,
                "record_fields": list(_link_fields(kind)),
            }
            if kind == "disclosure":
                waiting["digest"] = disclosure
            return await self._transition(
                run,
                step,
                ("pending",),
                {"status": "waiting_approval", "waiting": waiting},
                lambda current: {"state": "waiting_approval"},
                self._event(
                    run.project,
                    actor,
                    "step.pause",
                    "step",
                    run.id,
                    "recorded",
                    "SKILL_STEP_WAITING_" + kind.upper(),
                    {"ordinal": step.ordinal},
                ),
            )
        if link.kind != kind:
            raise skill_error("invalid", "SKILL_LINK_KIND_MISMATCH")
        if kind == "disclosure":
            if link.digest != disclosure or (step.waiting or {}).get("digest") != disclosure:
                raise skill_error("revision_conflict", "SKILL_DISCLOSURE_DIGEST_CHANGED")
            run, step, request = await self._dispatching(
                run, step, ("waiting_approval",), {"digest": disclosure}, 5
            )
            return await self._settle(
                run,
                step,
                {
                    "status": "satisfied",
                    "outcome": "satisfied",
                    "attempt_ref": str(request),
                    "result_ref": "disclosure:" + disclosure[:16],
                    "output_digest": disclosure,
                    "output": {"confirmed_digest": disclosure, "actor_channel": actor.channel},
                    "link": {"kind": "disclosure"},
                    "waiting": None,
                },
            )
        if definition.remote_observation and run.usage.provider_calls >= (
            run.budget.max_provider_calls
        ):
            return await self._settle_without_dispatch(
                run, step, ("waiting_approval",), "SKILL_PROVIDER_CALL_BUDGET_EXHAUSTED"
            )
        record = dict(link.record)
        run, step, request = await self._dispatching(
            run,
            step,
            ("waiting_approval",),
            {key: str(value) for key, value in record.items()},
            _STEP_SECONDS,
        )

        async def work() -> _Observation:
            inspection = await asyncio.wait_for(
                self._links.inspect(run.project, kind, record), timeout=_STEP_SECONDS
            )
            output: Json = dict(inspection.observed) | {
                "reference": inspection.reference,
                "remote_observation": inspection.remote_observation,
            }
            size = len(canonical(output))
            if run.usage.evidence_bytes + size > run.budget.max_evidence_bytes:
                return _unavailable("SKILL_EVIDENCE_BUDGET_EXHAUSTED")
            return _Observation(
                {
                    "status": inspection.outcome,
                    "outcome": inspection.outcome,
                    "code": _code(inspection.code),
                    "result_ref": inspection.reference,
                    "output_digest": skill_digest(output, domain="skill-output.v1"),
                    "output": output,
                    "link": {"kind": kind, **{name: str(value) for name, value in record.items()}},
                },
                evidence=size,
                provider=1 if definition.remote_observation else 0,
            )

        return await self._perform(run, step, request, work, "SKILL_LINK_DEADLINE")

    # ------------------------------------------------------------------ finalize and cancel

    async def _finalize(
        self,
        actor: Actor | None,
        run: SkillRun,
        steps: Sequence[SkillRunStep],
        *,
        forced: RunState | None = None,
        code: str | None = None,
    ) -> SkillRun:
        finished, audit = await self._finished(actor, run, steps, forced, code)
        return await self._db(self._store.update_run, finished, run.revision, audit)

    async def _finished(
        self,
        actor: Actor | None,
        run: SkillRun,
        steps: Sequence[SkillRunStep],
        forced: RunState | None,
        code: str | None,
    ) -> tuple[SkillRun, SkillAuditEvent]:
        result = await self._result(run, steps, forced)
        audit = self._event(
            run.project,
            actor,
            "run.finish",
            "run",
            run.id,
            "recorded",
            "SKILL_RUN_" + result.completion.upper(),
            {"verification": result.verification, "digest": result.digest},
        )
        finished = run.model_copy(
            update={
                "state": result.completion,
                "verification_outcome": result.verification,
                "result": result,
                "code": code,
                "pending_native_request_id": None,
                "revision": run.revision + 1,
                "updated_at": self._clock.now(),
            }
        )
        return finished, audit

    async def _result(
        self, run: SkillRun, steps: Sequence[SkillRunStep], forced: RunState | None
    ) -> SkillResult:
        by_ordinal = {step.ordinal: step for step in steps}
        mandatory = [step for step in steps if step.spec.mandatory]
        progressed = any(step.status in {"satisfied", "failed"} for step in steps)
        missing = [
            step
            for step in mandatory
            if step.status in {"unavailable", "blocked", "cancelled", "pending", "waiting_approval"}
        ]
        completion: RunState
        if forced is not None:
            completion = "partial" if forced == "blocked" and progressed else forced
        elif missing:
            completion = "partial" if progressed else "blocked"
        else:
            completion = "completed"
        verdicts = _obligation_verdicts(run, by_ordinal)
        mandatory_ids = [item.id for item in run.obligations if item.mandatory]
        verification: VerificationOutcome
        if not mandatory_ids:
            verification = "unverified"
        elif any(verdicts.get(item) == "violated" for item in mandatory_ids):
            verification = "failed"
        elif all(verdicts.get(item) == "satisfied" for item in mandatory_ids):
            verification = "passed"
        elif any(verdicts.get(item) == "unavailable" for item in mandatory_ids):
            verification = "unavailable"
        else:
            verification = "unverified"
        expansion_stops: list[StopCondition] = []
        version = await self._db(self._store.version, run.project, run.version)
        manifests = [version.manifest] if version.manifest else []
        for ident in run.pinned_versions:
            if ident != version.id:
                dependency = await self._db(self._store.version, run.project, ident)
                if dependency.manifest:
                    manifests.append(dependency.manifest)
        for manifest in manifests:
            expansion_stops.extend(manifest.result.stop_conditions)
        finding_names = {name for manifest in manifests for name in manifest.result.finding_steps}
        findings: list[Finding] = []
        for step in steps:
            short = step.spec.name.rsplit(".", 1)[-1]
            remote = bool(step.output and step.output.get("remote_observation"))
            if step.status == "failed" and short in finding_names:
                findings.append(
                    Finding(
                        step=step.spec.name,
                        operation=step.spec.operation,
                        kind="demonstrated_failure",
                        code=step.code,
                        evidence_ref=step.result_ref,
                    )
                )
            elif step.spec.mandatory and step.status in {"unavailable", "blocked"}:
                findings.append(
                    Finding(
                        step=step.spec.name,
                        operation=step.spec.operation,
                        kind="missing_evidence",
                        code=step.code,
                        evidence_ref=step.result_ref,
                    )
                )
            elif remote and step.status in {"satisfied", "failed"}:
                findings.append(
                    Finding(
                        step=step.spec.name,
                        operation=step.spec.operation,
                        kind="remote_observation",
                        code=step.code,
                        evidence_ref=step.result_ref,
                    )
                )
        any_failed = any(step.status == "failed" for step in steps)
        any_unavailable = any(step.status in {"unavailable", "blocked"} for step in steps)
        qualifications: dict[str, StopCondition] = {}
        for stop in expansion_stops:
            if (
                stop.applies == "always"
                or (stop.applies == "on_failed" and (any_failed or verification == "failed"))
                or (stop.applies == "on_unavailable" and any_unavailable)
                or (stop.applies == "on_partial" and completion == "partial")
            ):
                qualifications.setdefault(stop.code, stop)
        unmet = sorted(item for item in mandatory_ids if verdicts.get(item) != "satisfied")
        refs = sorted({step.result_ref for step in steps if step.result_ref})
        body: Json = {
            "completion": completion,
            "verification": verification,
            "findings": [item.model_dump(mode="json") for item in findings],
            "unmet": unmet,
            "refs": list(refs),
        }
        return SkillResult(
            completion=completion,
            verification=verification,
            findings=tuple(findings),
            unmet_obligations=tuple(unmet),
            next_action=version.manifest.result.next_action if version.manifest else "",
            evidence_refs=tuple(refs),
            qualifications=tuple(qualifications.values()),
            digest=skill_digest(body, domain="skill-result.v1"),
        )

    async def cancel(
        self,
        project: UUID,
        actor: Actor,
        run_id: UUID,
        request_id: UUID,
        expected_revision: int,
    ) -> Json:
        """Prevent further admissions. An in-flight step settles through its own CAS and
        remains visible; pending effect reconciliation is preserved."""
        self._enabled()

        async def compute() -> Json:
            run, steps = await self._load(project, run_id)
            if run.revision != expected_revision:
                raise skill_error("revision_conflict", "SKILL_RUN_REVISION_CHANGED")
            if run.state in TERMINAL_RUN_STATES:
                raise skill_error("revision_conflict", "SKILL_RUN_TERMINAL")
            run, updated = await self._close(
                actor, run, steps, "cancelled", "cancelled", "SKILL_RUN_CANCELLED", None
            )
            return self._run_view(run, updated) | {
                "in_flight": [step.ordinal for step in updated if step.status == "dispatching"]
            }

        return await self._guarded(
            project,
            actor,
            "run.cancel",
            "run",
            run_id,
            self._idempotent(
                project, request_id, "run.cancel", [str(run_id), expected_revision], compute
            ),
        )

    # ------------------------------------------------------------------ handoffs

    async def handoffs(self, project: UUID, run_id: UUID) -> Json:
        """Conditional Investigator / Plan questions and reviewable memory suggestions seeded
        from findings. Nothing is created or written automatically."""
        self._enabled()
        run = await self._db(self._store.run, project, run_id)
        if run.result is None:
            raise skill_error("revision_conflict", "SKILL_RUN_NOT_FINISHED")
        questions: list[JsonValue] = []
        memory: list[JsonValue] = []
        for finding in run.result.findings:
            condition = {
                "demonstrated_failure": "The procedure observed a failure",
                "missing_evidence": "Required evidence was unavailable",
                "remote_observation": "A remote report was observed (not independently verified)",
            }[finding.kind]
            question = (
                f"{condition} at step '{finding.step}' ({finding.operation}). If this holds, "
                "what is affected and what evidence would confirm or refute it?"
            )
            for target in ("investigation", "plan"):
                questions.append(
                    {
                        "target": target,
                        "status": "conditional",
                        "question": question,
                        "evidence_ref": finding.evidence_ref,
                        "code": finding.code,
                        "created": False,
                    }
                )
            if finding.kind == "demonstrated_failure":
                memory.append(
                    {
                        "status": "suggested",
                        "requires_review": True,
                        "written": False,
                        "summary": f"{run.qualified_name}: {finding.step} failed ({finding.code})",
                        "evidence_ref": finding.evidence_ref,
                        "expiry": "requires_operator_choice",
                        "conflicts": "check_existing_memory_before_writing",
                    }
                )
        return {
            "run": str(run.id),
            "result_digest": run.result.digest,
            "handoffs": questions,
            "memory_suggestions": memory,
        }


# ---------------------------------------------------------------------- helpers


def _trust_label(decision: str) -> str:
    return {
        "approved": "approved",
        "guidance_only": "guidance",
        "rejected": "rejected",
        "rolled_back": "rolled_back",
        "revoked": "revoked",
    }.get(decision, "recorded")


def _link_fields(kind: str) -> tuple[str, ...]:
    return LINK_FIELDS.get(kind, ())


def _need_ok(step: SkillRunStep, need: SkillRunStep) -> bool:
    """A needed step allows progress when satisfied, or when its outcome is exactly the one
    this step branches on."""
    if need.status == "satisfied":
        return True
    when = step.spec.when
    return (
        when is not None
        and when[0] == need.ordinal
        and need.outcome is not None
        and need.outcome in when[1]
    )


def _typed_input(
    spec: InputSpec, value: JsonValue, snapshot: UUID, snapshots: tuple[UUID, ...]
) -> JsonValue:
    def text(item: JsonValue) -> str:
        if not isinstance(item, str) or len(item) > spec.max_length:
            raise skill_error("invalid", "SKILL_INPUT_INVALID")
        if any(ord(char) < 32 and char not in "\t\n" for char in item):
            raise skill_error("invalid", "SKILL_INPUT_INVALID")
        return item

    def uuid(item: JsonValue) -> str:
        try:
            return str(UUID(text(item)))
        except ValueError:
            raise skill_error("invalid", "SKILL_INPUT_INVALID") from None

    kind = spec.kind
    if kind in {"string", "text"}:
        return text(value)
    if kind == "integer":
        if type(value) is not int or abs(value) > 2**31:
            raise skill_error("invalid", "SKILL_INPUT_INVALID")
        return value
    if kind == "boolean":
        if type(value) is not bool:
            raise skill_error("invalid", "SKILL_INPUT_INVALID")
        return value
    if kind == "uuid":
        return uuid(value)
    if kind == "snapshot":
        selected = uuid(value)
        if UUID(selected) not in (snapshot, *snapshots):
            raise skill_error("denial", "SKILL_SNAPSHOT_NOT_ADMITTED")
        return selected
    if kind == "sha":
        if not re.fullmatch(r"[0-9a-f]{40}", text(value)):
            raise skill_error("invalid", "SKILL_INPUT_INVALID")
        return value
    if kind == "digest":
        if not re.fullmatch(r"[0-9a-f]{64}", text(value)):
            raise skill_error("invalid", "SKILL_INPUT_INVALID")
        return value
    if kind == "path":
        path = text(value)
        if path.startswith("/") or "\\" in path or ".." in path.split("/") or "\0" in path:
            raise skill_error("invalid", "SKILL_INPUT_INVALID")
        return path
    if kind == "enum":
        if text(value) not in spec.choices:
            raise skill_error("invalid", "SKILL_INPUT_INVALID")
        return value
    if not isinstance(value, list) or len(value) > 16:
        raise skill_error("invalid", "SKILL_INPUT_INVALID")
    if kind == "string_list":
        return [text(item) for item in value]
    return [uuid(item) for item in value]


def _scalar(value: JsonValue) -> bool:
    if isinstance(value, (str, int, bool)):
        return True
    return (
        isinstance(value, list)
        and len(value) <= 16
        and all(isinstance(item, (str, int, bool)) for item in value)
    )


def _arguments(spec: ExpandedStep, inputs: Json, by_ordinal: Mapping[int, SkillRunStep]) -> Json:
    """Resolve typed bindings. Only scalars (or short scalar lists) cross between steps."""
    result: Json = {}
    for name, binding in spec.arguments.items():
        value = _binding(binding, inputs, by_ordinal)
        if value is None:
            continue
        result[name] = value
    return result


def _binding(
    binding: ResolvedBinding, inputs: Json, by_ordinal: Mapping[int, SkillRunStep]
) -> JsonValue:
    if binding.kind == "value":
        value = binding.value
        return list(value) if isinstance(value, tuple) else value
    if binding.kind == "input":
        assert binding.input is not None
        return inputs.get(binding.input)
    assert binding.ordinal is not None and binding.field is not None
    source = by_ordinal.get(binding.ordinal)
    if source is None or source.output is None or binding.field not in source.output:
        raise skill_error("unavailable", "SKILL_BINDING_UNAVAILABLE")
    value = source.output[binding.field]
    if not _scalar(value):
        raise skill_error("invalid", "SKILL_BINDING_NOT_SCALAR")
    return value


def _disclosure_digest(run: SkillRun, by_ordinal: Mapping[int, SkillRunStep]) -> str:
    """The exact evidence the operator confirms for disclosure: settled result references and
    output digests so far, bound to the run and closure."""
    evidence = sorted(
        [step.ordinal, step.result_ref, step.output_digest]
        for step in by_ordinal.values()
        if step.status in {"satisfied", "failed"}
    )
    return skill_digest([str(run.id), run.closure_digest, evidence], domain="skill-disclosure.v1")


def _obligation_verdicts(run: SkillRun, by_ordinal: Mapping[int, SkillRunStep]) -> dict[str, str]:
    """Skill obligations are decided by their evidence steps' native outcomes; remote
    observations never satisfy them. Plan (base) obligations are decided only by a linked
    native verification report."""
    verdicts: dict[str, str] = {}
    linked: dict[str, str] = {}
    for step in by_ordinal.values():
        if step.spec.operation == "verification.link" and step.output:
            reported = step.output.get("verdicts")
            if isinstance(reported, dict):
                for key, value in reported.items():
                    if isinstance(value, str):
                        linked[key] = value
    for obligation in run.obligations:
        ordinals = run.obligation_steps.get(obligation.id)
        if ordinals is None:
            outcome = linked.get(obligation.id)
            verdicts[obligation.id] = (
                "satisfied"
                if outcome == "satisfied"
                else "violated"
                if outcome == "violated"
                else "unresolved"
            )
            continue
        evidence = [by_ordinal[item] for item in ordinals]
        if any(
            step.outcome == "failed" and not (step.output or {}).get("remote_observation")
            for step in evidence
        ):
            verdicts[obligation.id] = "violated"
        elif evidence and all(
            step.outcome == "satisfied" and not (step.output or {}).get("remote_observation")
            for step in evidence
        ):
            verdicts[obligation.id] = "satisfied"
        elif any(step.status in {"unavailable", "blocked"} for step in evidence):
            verdicts[obligation.id] = "unavailable"
        else:
            verdicts[obligation.id] = "unresolved"
    return verdicts
