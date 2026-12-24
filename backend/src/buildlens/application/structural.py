"""Explicit structural-analysis use case and its platform-neutral ports."""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from threading import Lock
from typing import Literal, Protocol
from uuid import UUID, uuid4

from buildlens.application.errors import PrerequisiteError
from buildlens.application.projects import ProjectNotFoundError
from buildlens.application.snapshots import SnapshotNotFoundError
from buildlens.application.source_ports import SourceReadError
from buildlens.domain.architecture_literals import ROWS_PER_RUN
from buildlens.domain.eligibility import exclusion_reason
from buildlens.domain.entities import Artifact, Project, ProjectVersion
from buildlens.domain.extractors import (
    LITERAL_EXTRACTORS,
    PYTHON_FACTS,
    SYNTAX_ONLY_LANGUAGES,
    UNSUPPORTED_SOURCE_LANGUAGES,
    LanguageSupport,
    extractor_contract_digest,
    language_for,
)
from buildlens.domain.source import PARSER_VERSION, structural_contract
from buildlens.domain.structural import (
    GENERATED_ARTIFACT,
    UNSUPPORTED_LANGUAGE,
    ArtifactAnalysis,
    ArtifactExtraction,
    ImportReference,
    ParseDiagnostic,
    StructuralAnalysis,
    Symbol,
    structural_coverage,
    unparsed_code,
)


class AnalysisNotFoundError(Exception):
    pass


class AnalysisContentUnavailableError(Exception):
    pass


class AnalysisBusyError(Exception):
    pass


class AnalysisConflictError(Exception):
    pass


class AnalysisUnavailableError(Exception):
    pass


class StructuralAnalysisStore(Protocol):
    def get_project(self, project_id: UUID) -> Project | None: ...
    def get_snapshot(self, project_id: UUID, snapshot_id: UUID) -> ProjectVersion | None: ...
    def candidate_artifacts(self, project_id: UUID, snapshot_id: UUID) -> list[Artifact]: ...
    def latest_attempt(self, project_id: UUID, snapshot_id: UUID) -> StructuralAnalysis | None: ...
    def run(
        self, project_id: UUID, snapshot_id: UUID, run_id: UUID
    ) -> StructuralAnalysis | None: ...
    def history(
        self, project_id: UUID, snapshot_id: UUID, limit: int, offset: int
    ) -> tuple[list[StructuralAnalysis], int]: ...
    def latest_analysis(self, project_id: UUID, snapshot_id: UUID) -> StructuralAnalysis | None: ...
    def reusable_artifacts(
        self, project_id: UUID, snapshot_id: UUID
    ) -> dict[UUID, ArtifactAnalysis]: ...
    def baselines(
        self, project_id: UUID, snapshot_id: UUID, artifact_ids: Sequence[UUID]
    ) -> dict[UUID, UUID]: ...
    def save_replacement(
        self, project_id: UUID, snapshot_id: UUID, analysis: StructuralAnalysis
    ) -> StructuralAnalysis: ...
    def artifact_page(
        self,
        project_id: UUID,
        snapshot_id: UUID,
        limit: int,
        offset: int,
        outcome: str | None,
        run_id: UUID | None = None,
    ) -> tuple[list[ArtifactAnalysis], int, UUID | None]: ...
    def symbol_page(
        self,
        project_id: UUID,
        snapshot_id: UUID,
        limit: int,
        offset: int,
        artifact_id: UUID | None,
        kind: str | None,
        name: str | None,
        run_id: UUID | None = None,
        current_only: bool = False,
    ) -> tuple[list[Symbol], int, UUID | None]: ...
    def symbol(
        self,
        project_id: UUID,
        snapshot_id: UUID,
        symbol_id: UUID,
        run_id: UUID | None = None,
        current_only: bool = False,
    ) -> Symbol | None: ...
    def import_page(
        self,
        project_id: UUID,
        snapshot_id: UUID,
        limit: int,
        offset: int,
        artifact_id: UUID | None,
        owner_id: UUID | None,
        run_id: UUID | None = None,
        current_only: bool = False,
    ) -> tuple[list[ImportReference], int, UUID | None]: ...


class ArtifactAnalyzer(Protocol):
    def analyze(
        self,
        analysis_id: UUID,
        version_id: UUID,
        artifact_id: UUID,
        root: str,
        locator: str,
        max_bytes: int,
        expected_root_identity: tuple[int, int] | None,
        timeout: float,
        language: str = "Python",
    ) -> ArtifactAnalysis: ...
    def extract_facts(
        self,
        root: str,
        locator: str,
        max_bytes: int,
        expected_root_identity: tuple[int, int] | None,
        timeout: float,
        symbols: tuple[Symbol, ...],
    ) -> tuple[ArtifactExtraction, str, int]: ...
    def extract_additional(
        self,
        root: str,
        locator: str,
        max_bytes: int,
        expected_root_identity: tuple[int, int] | None,
        timeout: float,
        language: str,
        extractors: tuple[str, ...],
    ) -> tuple[tuple[ArtifactExtraction, ...], str, int]: ...
    def close(self) -> None: ...


def _language(artifact: Artifact) -> str | None:
    language = artifact.metadata.language if artifact.metadata else None
    if language_for(language, artifact.locator) or language in UNSUPPORTED_SOURCE_LANGUAGES:
        return language
    return None


def _reused(extraction: ArtifactExtraction) -> ArtifactExtraction:
    return replace(
        extraction,
        id=uuid4(),
        execution_mode="reused",
        reuse_source_extraction_id=extraction.id,
    )


@dataclass
class _Operation:
    """One run's source access: where to read, how long and how much is left."""

    analysis_id: UUID
    snapshot: ProjectVersion
    root: str
    expected_root: tuple[int, int] | None
    deadline: float
    consumed: int = 0
    outcomes: dict[UUID, ArtifactAnalysis] = field(default_factory=dict)

    def expired(self) -> bool:
        return time.monotonic() > self.deadline

    def timeout(self, artifact_timeout: float) -> float:
        return min(artifact_timeout, max(0.001, self.deadline - time.monotonic()))


class StructuralAnalysisService:
    """Runs the extractors over a snapshot, reusing every verified result that still applies.

    Reuse reads nothing and is never subject to the parse deadline or the byte budget. What is left
    of the budget goes to changed files that already had evidence, then to additive passes of reused
    files, then to new files. A run that nevertheless loses coverage to a limit is stored but not
    activated unless the caller accepts the loss; repeating it continues from the stored results.
    """

    def __init__(
        self,
        store: StructuralAnalysisStore,
        analyzer: ArtifactAnalyzer,
        lock: Lock | None = None,
        *,
        max_source_bytes: int = 1_048_576,
        max_total_bytes: int = 67_108_864,
        max_artifacts: int = 5_000,
        artifact_timeout_seconds: float = 3,
        overall_timeout_seconds: float = 60,
    ) -> None:
        if (
            min(
                max_source_bytes,
                max_total_bytes,
                max_artifacts,
                artifact_timeout_seconds,
                overall_timeout_seconds,
            )
            <= 0
            or max_source_bytes > max_total_bytes
        ):
            raise ValueError("Structural limits must be positive and consistent.")
        self._artifact_timeout_seconds = artifact_timeout_seconds
        self._store, self._analyzer, self._lock = (
            store,
            analyzer,
            lock or Lock(),
        )
        (
            self._max_source_bytes,
            self._max_total_bytes,
            self._max_artifacts,
            self._overall_timeout_seconds,
        ) = max_source_bytes, max_total_bytes, max_artifacts, overall_timeout_seconds

    def analyse(
        self, project_id: UUID, snapshot_id: UUID, *, accept_coverage_loss: bool = False
    ) -> StructuralAnalysis:
        project = self._store.get_project(project_id)
        if project is None:
            raise ProjectNotFoundError(f"Project {project_id} was not found.")
        snapshot = self._store.get_snapshot(project_id, snapshot_id)
        if snapshot is None:
            raise SnapshotNotFoundError("Repository snapshot was not found.")
        if not snapshot.canonical_root or snapshot.scan_status not in {"complete", "partial"}:
            raise PrerequisiteError("Snapshot is not eligible for structural analysis.")
        if os.name != "posix":
            raise AnalysisUnavailableError(
                "No secure source-reader adapter is available on this platform."
            )
        if not self._lock.acquire(blocking=False):
            raise AnalysisBusyError("Another structural analysis is already running.")
        try:
            started = datetime.now(UTC)
            captured = self._store.latest_attempt(project_id, snapshot_id)
            predecessor = (
                self._store.get_snapshot(project_id, snapshot.predecessor_id)
                if snapshot.predecessor_id
                else None
            )
            candidates = self._store.candidate_artifacts(project_id, snapshot_id)
            reusable = self._store.reusable_artifacts(project_id, snapshot_id)
            operation = _Operation(
                uuid4(),
                snapshot,
                snapshot.canonical_root,
                (
                    int(str(snapshot.root_observation["device"])),
                    int(str(snapshot.root_observation["inode"])),
                )
                if snapshot.root_observation
                else None,
                time.monotonic() + self._overall_timeout_seconds,
            )
            covered = self._run(project_id, operation, candidates, reusable)
            outcomes = self._within_literal_budget(
                [operation.outcomes[artifact.id] for artifact in candidates]
            )
            coverage = structural_coverage(
                outcomes, SYNTAX_ONLY_LANGUAGES, covered, accept_coverage_loss
            )
            parsed = any(item.outcome == "parsed" for item in outcomes)
            gaps = (
                any(
                    item.outcome != "parsed" and unparsed_code(item) != GENERATED_ARTIFACT
                    for item in outcomes
                )
                or snapshot.scan_status == "partial"
            )
            outcome: Literal["complete", "partial", "failed"] = (
                "failed" if gaps and not parsed else "partial" if gaps else "complete"
            )
            analysis = StructuralAnalysis(
                operation.analysis_id,
                snapshot_id,
                started,
                datetime.now(UTC),
                outcome,
                PARSER_VERSION,
                sys.version.split()[0],
                snapshot.policy_version or "unknown",
                {
                    "max_source_bytes": self._max_source_bytes,
                    "max_total_bytes": self._max_total_bytes,
                    "max_artifacts": self._max_artifacts,
                },
                (),
                outcomes,
                captured_predecessor_analysis_id=(
                    predecessor.active_analysis_id if predecessor else None
                ),
                producer_contract=structural_contract(),
                captured_active_analysis_id=snapshot.active_analysis_id,
                captured_latest_revision=captured.revision if captured else 0,
                coverage=coverage,
            )
            try:
                return self._store.save_replacement(project_id, snapshot_id, analysis)
            except AnalysisConflictError:
                raise
            except Exception as error:
                raise AnalysisUnavailableError(
                    "Structural analysis could not be persisted."
                ) from error
        finally:
            self._analyzer.close()
            self._lock.release()

    def _run(
        self,
        project_id: UUID,
        operation: _Operation,
        candidates: Sequence[Artifact],
        reusable: dict[UUID, ArtifactAnalysis],
    ) -> frozenset[UUID]:
        """Fill ``operation.outcomes`` and return the artifacts that already had evidence."""
        reused: list[tuple[Artifact, LanguageSupport]] = []
        pending: list[tuple[Artifact, LanguageSupport]] = []
        for artifact in candidates:
            metadata = artifact.metadata
            support = language_for(_language(artifact), artifact.locator)
            if (
                not metadata
                or exclusion_reason(artifact.locator, False)
                or metadata.ignore_status != "not_ignored"
            ):
                self._skip(operation, artifact, "CURRENT_POLICY_EXCLUDED")
            elif support is None:
                self._skip(
                    operation,
                    artifact,
                    UNSUPPORTED_LANGUAGE
                    if metadata.language in UNSUPPORTED_SOURCE_LANGUAGES
                    else GENERATED_ARTIFACT,
                )
            elif artifact.id in reusable:
                reused.append((artifact, support))
            else:
                pending.append((artifact, support))
        baselines = self._store.baselines(
            project_id, operation.snapshot.id, [artifact.id for artifact, _ in pending]
        )
        remaining = self._max_artifacts - len(reused)
        changed = [item for item in pending if item[0].id in baselines]
        new = [item for item in pending if item[0].id not in baselines]
        for position, (artifact, support) in enumerate(changed):
            if position >= remaining or operation.expired():
                self._skip(operation, artifact, "OPERATION_LIMIT")
            else:
                self._parse(operation, artifact, support, baselines[artifact.id])
        for artifact, support in reused:
            self._reuse(operation, artifact, support, reusable[artifact.id])
        for position, (artifact, support) in enumerate(new, len(changed)):
            if position >= remaining or operation.expired():
                self._skip(operation, artifact, "OPERATION_LIMIT")
            else:
                self._parse(operation, artifact, support, None)
        return frozenset(baselines) | {artifact.id for artifact, _ in reused}

    def _skip(self, operation: _Operation, artifact: Artifact, code: str) -> None:
        operation.outcomes[artifact.id] = self._skipped(
            operation.analysis_id, operation.snapshot.id, artifact, code
        )

    def _parse(
        self,
        operation: _Operation,
        artifact: Artifact,
        support: LanguageSupport,
        baseline_id: UUID | None,
    ) -> None:
        size = artifact.metadata.size_bytes if artifact.metadata else None
        if size is None or size > self._max_source_bytes:
            self._skip(operation, artifact, "SOURCE_TOO_LARGE")
            return
        if operation.consumed + size > self._max_total_bytes:
            self._skip(operation, artifact, "TOTAL_SOURCE_LIMIT")
            return
        try:
            result = self._analyzer.analyze(
                operation.analysis_id,
                operation.snapshot.id,
                artifact.id,
                operation.root,
                artifact.locator,
                min(self._max_source_bytes, self._max_total_bytes - operation.consumed),
                operation.expected_root,
                operation.timeout(self._artifact_timeout_seconds),
                language=support.language,
            )
        except SourceReadError as error:
            operation.consumed += error.bytes_consumed
            if error.code == "ARTIFACT_TIMEOUT" and operation.expired():
                # The operation ran out of time, not this artifact.
                self._skip(operation, artifact, "OPERATION_LIMIT")
                return
            operation.outcomes[artifact.id] = replace(
                self._skipped(operation.analysis_id, operation.snapshot.id, artifact, error.code),
                outcome="failed",
                language=support.language,
            )
            return
        operation.consumed += result.bytes_consumed
        if (
            operation.snapshot.legacy_unverified
            or artifact.content_fingerprint is None
            or artifact.fingerprint_status != "fingerprinted"
        ):
            result = self._rejected(
                result,
                "SNAPSHOT_FINGERPRINT_UNAVAILABLE",
                "Snapshot-time source fingerprint is unavailable.",
            )
        elif result.input_fingerprint != artifact.content_fingerprint.digest:
            result = self._rejected(
                result,
                "SOURCE_DIFFERS_FROM_SNAPSHOT",
                "Source changed after the snapshot was observed.",
            )
        else:
            result = replace(
                result, snapshot_verified=True, baseline_artifact_analysis_id=baseline_id
            )
        operation.outcomes[artifact.id] = self._owned(
            result, operation.analysis_id, operation.snapshot.id
        )

    @staticmethod
    def _rejected(result: ArtifactAnalysis, code: str, message: str) -> ArtifactAnalysis:
        # The rejection leads: coverage counts an unparsed artifact by its first diagnostic.
        return replace(
            result,
            outcome="failed",
            symbols=(),
            imports=(),
            extractions=(),
            declaration_extraction_id=None,
            snapshot_verified=False,
            diagnostics=(ParseDiagnostic(code, message, "error"), *result.diagnostics),
        )

    def _reuse(
        self,
        operation: _Operation,
        artifact: Artifact,
        support: LanguageSupport,
        reusable: ArtifactAnalysis,
    ) -> None:
        """Keep the declarations and identities; only a missing additive pass reads the source."""
        extractions: list[ArtifactExtraction] = []
        declaration_id: UUID | None = None
        source_declaration = reusable.declaration_extraction
        if source_declaration is not None:
            copied = _reused(source_declaration)
            extractions.append(copied)
            declaration_id = copied.id
        missing: list[str] = []
        for name in support.additional_extractors:
            current = next(
                (
                    item
                    for item in reusable.extractions
                    if item.extractor == name
                    and item.outcome == "extracted"
                    and item.contract_digest == extractor_contract_digest(name)
                    and item.input_fingerprint == reusable.input_fingerprint
                ),
                None,
            )
            if current is not None:
                extractions.append(_reused(current))
            else:
                missing.append(name)
        if missing and operation.expired():
            extractions.extend(self._failed_extraction(name, "OPERATION_LIMIT") for name in missing)
            missing = []
        if PYTHON_FACTS in missing:
            extracted, consumed = self._additional(
                PYTHON_FACTS,
                operation.root,
                artifact,
                reusable,
                min(self._max_source_bytes, self._max_total_bytes - operation.consumed),
                operation.expected_root,
                operation.timeout(self._artifact_timeout_seconds),
            )
            operation.consumed += consumed
            extractions.append(extracted)
        literals = tuple(name for name in missing if name in LITERAL_EXTRACTORS)
        if literals:
            # Stage 14: one verified read for every missing literal pass.
            added, consumed = self._literals(
                literals,
                support.language,
                operation.root,
                artifact,
                reusable,
                min(self._max_source_bytes, self._max_total_bytes - operation.consumed),
                operation.expected_root,
                operation.timeout(self._artifact_timeout_seconds),
            )
            operation.consumed += consumed
            extractions.extend(added)
        operation.outcomes[artifact.id] = self._owned(
            replace(
                reusable,
                locator=artifact.locator,
                artifact_id=artifact.id,
                read_started_at=None,
                read_completed_at=None,
                execution_mode="reused",
                baseline_artifact_analysis_id=reusable.id,
                reuse_source_artifact_analysis_id=reusable.id,
                language=support.language,
                declaration_extraction_id=declaration_id,
                extractions=tuple(extractions),
            ),
            operation.analysis_id,
            operation.snapshot.id,
        )

    def _within_literal_budget(
        self, outcomes: Sequence[ArtifactAnalysis]
    ) -> tuple[ArtifactAnalysis, ...]:
        """Apply the per-run literal row budget in locator order, independent of parse order."""
        used = [0]
        values = []
        for item in outcomes:
            capped = []
            for extraction in item.extractions:
                capped.append(self._cap(extraction, used))
                used[0] += len(capped[-1].literals)
            values.append(replace(item, extractions=tuple(capped)))
        return tuple(values)

    def _additional(
        self,
        extractor: str,
        root: str,
        artifact: Artifact,
        reusable: ArtifactAnalysis,
        max_bytes: int,
        expected_root: tuple[int, int] | None,
        timeout: float,
    ) -> tuple[ArtifactExtraction, int]:
        """Run one additive pass for reused declarations, verified against the snapshot."""
        if extractor != PYTHON_FACTS:
            raise ValueError(f"No additive runner for {extractor!r}")
        try:
            extraction, fingerprint, consumed = self._analyzer.extract_facts(
                root, artifact.locator, max_bytes, expected_root, timeout, reusable.symbols
            )
        except SourceReadError as error:
            return self._failed_extraction(extractor, error.code), error.bytes_consumed
        if (
            artifact.content_fingerprint is None
            or fingerprint != artifact.content_fingerprint.digest
            or fingerprint != reusable.input_fingerprint
        ):
            return self._failed_extraction(extractor, "SOURCE_DIFFERS_FROM_SNAPSHOT"), consumed
        return extraction, consumed

    def _literals(
        self,
        extractors: tuple[str, ...],
        language: str,
        root: str,
        artifact: Artifact,
        reusable: ArtifactAnalysis,
        max_bytes: int,
        expected_root: tuple[int, int] | None,
        timeout: float,
    ) -> tuple[tuple[ArtifactExtraction, ...], int]:
        """Stage 14 literal passes for reused declarations; failures stay confined to the pass."""
        try:
            values, fingerprint, consumed = self._analyzer.extract_additional(
                root, artifact.locator, max_bytes, expected_root, timeout, language, extractors
            )
        except SourceReadError as error:
            return (
                tuple(self._failed_extraction(name, error.code) for name in extractors),
                error.bytes_consumed,
            )
        if (
            artifact.content_fingerprint is None
            or fingerprint != artifact.content_fingerprint.digest
            or fingerprint != reusable.input_fingerprint
        ):
            return (
                tuple(
                    self._failed_extraction(name, "SOURCE_DIFFERS_FROM_SNAPSHOT")
                    for name in extractors
                ),
                consumed,
            )
        return values, consumed

    def _cap(self, extraction: ArtifactExtraction, used: list[int]) -> ArtifactExtraction:
        """Fail a literal pass that would exceed the per-run row budget (never truncate it)."""
        if extraction.extractor not in LITERAL_EXTRACTORS:
            return extraction
        if used[0] + len(extraction.literals) <= ROWS_PER_RUN:
            return extraction
        return self._failed_extraction(extraction.extractor, "LITERAL_RUN_LIMIT")

    @staticmethod
    def _failed_extraction(extractor: str, code: str) -> ArtifactExtraction:
        from buildlens.domain.extractors import extractor_contract

        contract = extractor_contract(extractor) or {}
        digest_value = extractor_contract_digest(extractor) or "0" * 64
        return ArtifactExtraction(
            uuid4(),
            extractor,
            contract,
            digest_value,
            "failed",
            None,
            (ParseDiagnostic(code, "Additive extraction did not complete.", "error"),),
        )

    @staticmethod
    def _skipped(
        analysis_id: UUID, version_id: UUID, artifact: Artifact, code: str
    ) -> ArtifactAnalysis:
        return ArtifactAnalysis(
            uuid4(),
            analysis_id,
            version_id,
            artifact.id,
            artifact.locator,
            "skipped",
            None,
            None,
            None,
            None,
            None,
            (ParseDiagnostic(code, "Artifact was not read during this analysis.", "warning"),),
            language=_language(artifact),
        )

    @staticmethod
    def _owned(result: ArtifactAnalysis, analysis_id: UUID, version_id: UUID) -> ArtifactAnalysis:
        artifact_id = uuid4()
        symbol_ids: dict[UUID, UUID] = {}
        for symbol in result.symbols:
            symbol_ids[symbol.id] = uuid4()
        symbols = tuple(
            replace(
                value,
                id=symbol_ids[value.id],
                artifact_analysis_id=artifact_id,
                parent_id=symbol_ids.get(value.parent_id) if value.parent_id else None,
            )
            for value in result.symbols
        )
        imports = tuple(
            replace(
                value,
                id=uuid4(),
                artifact_analysis_id=artifact_id,
                owner_symbol_id=symbol_ids.get(value.owner_symbol_id)
                if value.owner_symbol_id
                else None,
            )
            for value in result.imports
        )

        def remap(value: UUID | None) -> UUID | None:
            return symbol_ids.get(value) if value else None

        extractions = tuple(
            replace(
                item,
                symbol_facts=tuple(
                    replace(fact, symbol_id=symbol_ids[fact.symbol_id])
                    for fact in item.symbol_facts
                    if fact.symbol_id in symbol_ids
                ),
                references=tuple(
                    replace(ref, owner_symbol_id=remap(ref.owner_symbol_id))
                    for ref in item.references
                ),
                exports=tuple(
                    replace(value, owner_symbol_id=remap(value.owner_symbol_id))
                    for value in item.exports
                ),
            )
            for item in result.extractions
        )
        return replace(
            result,
            id=artifact_id,
            structural_analysis_id=analysis_id,
            project_version_id=version_id,
            symbols=symbols,
            imports=imports,
            extractions=extractions,
        )

    def require_snapshot(self, project_id: UUID, snapshot_id: UUID) -> None:
        if self._store.get_project(project_id) is None:
            raise ProjectNotFoundError("Project was not found.")
        if self._store.get_snapshot(project_id, snapshot_id) is None:
            raise SnapshotNotFoundError("Repository snapshot was not found.")

    def latest_analysis(self, project_id: UUID, snapshot_id: UUID) -> StructuralAnalysis | None:
        self.require_snapshot(project_id, snapshot_id)
        return self._store.latest_analysis(project_id, snapshot_id)

    def latest_attempt(self, project_id: UUID, snapshot_id: UUID) -> StructuralAnalysis | None:
        self.require_snapshot(project_id, snapshot_id)
        return self._store.latest_attempt(project_id, snapshot_id)

    def history(
        self, project_id: UUID, snapshot_id: UUID, limit: int, offset: int
    ) -> tuple[list[StructuralAnalysis], int]:
        self.require_snapshot(project_id, snapshot_id)
        return self._store.history(project_id, snapshot_id, limit, offset)

    def run(self, project_id: UUID, snapshot_id: UUID, run_id: UUID) -> StructuralAnalysis | None:
        self.require_snapshot(project_id, snapshot_id)
        return self._store.run(project_id, snapshot_id, run_id)

    def artifact_page(
        self,
        project_id: UUID,
        snapshot_id: UUID,
        limit: int,
        offset: int,
        outcome: str | None,
        run_id: UUID | None = None,
    ) -> tuple[list[ArtifactAnalysis], int, UUID | None]:
        self.require_snapshot(project_id, snapshot_id)
        return self._store.artifact_page(
            project_id,
            snapshot_id,
            limit,
            offset,
            outcome,
            self.content_run(project_id, snapshot_id, run_id),
        )

    def symbol_page(
        self,
        project_id: UUID,
        snapshot_id: UUID,
        limit: int,
        offset: int,
        artifact_id: UUID | None,
        kind: str | None,
        name: str | None,
        run_id: UUID | None = None,
    ) -> tuple[list[Symbol], int, UUID | None]:
        self.require_snapshot(project_id, snapshot_id)
        return self._store.symbol_page(
            project_id,
            snapshot_id,
            limit,
            offset,
            artifact_id,
            kind,
            name,
            self.content_run(project_id, snapshot_id, run_id),
            current_only=run_id is None,
        )

    def symbol(
        self, project_id: UUID, snapshot_id: UUID, symbol_id: UUID, run_id: UUID | None = None
    ) -> Symbol | None:
        self.require_snapshot(project_id, snapshot_id)
        return self._store.symbol(
            project_id,
            snapshot_id,
            symbol_id,
            self.content_run(project_id, snapshot_id, run_id),
            current_only=run_id is None,
        )

    def import_page(
        self,
        project_id: UUID,
        snapshot_id: UUID,
        limit: int,
        offset: int,
        artifact_id: UUID | None,
        owner_id: UUID | None,
        run_id: UUID | None = None,
    ) -> tuple[list[ImportReference], int, UUID | None]:
        self.require_snapshot(project_id, snapshot_id)
        return self._store.import_page(
            project_id,
            snapshot_id,
            limit,
            offset,
            artifact_id,
            owner_id,
            self.content_run(project_id, snapshot_id, run_id),
            current_only=run_id is None,
        )

    def content_run(self, project_id: UUID, snapshot_id: UUID, run_id: UUID | None) -> UUID:
        value = (
            self._store.run(project_id, snapshot_id, run_id)
            if run_id
            else self._store.latest_analysis(project_id, snapshot_id)
        )
        if run_id and value is None:
            raise AnalysisNotFoundError("Structural run was not found.")
        if value is None or value.quarantined or value.producer_contract != structural_contract():
            raise AnalysisContentUnavailableError("Compatible structural evidence is unavailable.")
        return value.id
