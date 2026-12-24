"""One explicit, resumable onboarding pipeline over the existing native services (Stage 39).

Freshness is never re-implemented here: every stage is judged by the check its own service already
uses for authoritative reads. Resuming after an interruption is planning again, because finished
stages are fresh. A stage result counts only when its run is the current, fresh authority.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol
from uuid import UUID

from buildlens.application.architecture import (
    ArchitectureBusyError,
    ArchitectureConflictError,
    ArchitectureRequiredError,
    ArchitectureStaleError,
)
from buildlens.application.architecture_builder import ArchitectureBuildError
from buildlens.application.embeddings import (
    EmbeddingBusyError,
    EmbeddingConflictError,
    EmbeddingLimitError,
    EmbeddingUnavailableError,
)
from buildlens.application.flow import (
    FlowBusyError,
    FlowConflictError,
    FlowInputsInconsistentError,
    FlowRequiredError,
    FlowStaleError,
)
from buildlens.application.flow_builder import FlowBuildError
from buildlens.application.flow_evidence import (
    FlowEvidenceBusyError,
    FlowEvidenceConflictError,
    FlowEvidenceLimitError,
    FlowEvidenceRequiredError,
    FlowEvidenceStaleError,
    FlowEvidenceUnavailableError,
    FlowStructureRequiredError,
)
from buildlens.application.jobs import JobFailure
from buildlens.application.processing import (
    CurrentContentUnavailableError,
    ProcessingBusyError,
    ProcessingConflictError,
    ProcessingUnavailableError,
)
from buildlens.application.projects import ProjectNotFoundError
from buildlens.application.semantic_catalog import (
    SemanticCatalogBusyError,
    SemanticCatalogConflictError,
    SemanticCatalogRequiredError,
    SemanticCatalogStaleError,
    SemanticPrerequisiteError,
)
from buildlens.application.snapshots import (
    RepositoryComparison,
    ScanBusyError,
    SnapshotConflictError,
    SnapshotNotFoundError,
)
from buildlens.application.structural import (
    AnalysisBusyError,
    AnalysisConflictError,
    AnalysisUnavailableError,
)
from buildlens.domain.entities import ProjectVersion
from buildlens.domain.inspection import InspectionError
from buildlens.domain.jobs import JobResult, StageReference
from buildlens.domain.pipeline import (
    STAGE_BY_NAME,
    STAGES,
    PipelinePlan,
    SnapshotChoice,
    StageName,
    StageObservation,
    plan_pipeline,
)

MISSING = StageObservation("missing")
Report = Callable[[StageName, str], None]


class PipelinePlanChangedError(Exception):
    """The confirmed digest no longer describes what would run."""


class PipelineBlockedError(Exception):
    def __init__(self, stages: Sequence[str]) -> None:
        super().__init__("A required stage cannot run: " + ", ".join(stages))


class SnapshotRequiredError(Exception):
    pass


class PipelineServices(Protocol):
    """The native services, however the caller composed their stores and locks."""

    @property
    def snapshots(self) -> Any: ...
    @property
    def structure(self) -> Any: ...
    @property
    def processing(self) -> Any: ...
    @property
    def embeddings(self) -> Any: ...
    @property
    def catalog(self) -> Any: ...
    @property
    def architecture(self) -> Any: ...
    @property
    def flow_evidence(self) -> Any: ...
    @property
    def flow(self) -> Any: ...


# --------------------------------------------------------------------------- observation


def _counts(values: Mapping[str, object]) -> dict[str, int]:
    return {
        key: value
        for key, value in values.items()
        if isinstance(value, int) and not isinstance(value, bool) and value > 0
    }


def _gaps(stage: StageName, run: Any) -> dict[str, int]:
    """Non-zero counts of what a run says it did not cover, in its own words."""
    if stage == "structure":
        coverage = getattr(run, "coverage", None)
        if coverage:
            keys = (
                "unsupported_source_artifacts",
                "syntax_only_artifacts",
                "partially_parsed",
                "incomplete_passes",
                "skipped_by_limit",
                "lost_to_limit",
            )
            return _counts({key: coverage.get(key) for key in keys})
        return _counts({key: run.summary.get(key) for key in ("failed", "skipped")})
    if stage == "processing":
        return _counts({"gaps": run.coverage.get("gaps")})
    if stage == "catalog":
        return _counts({"skipped_artifacts": run.coverage.get("skipped_artifacts")})
    if stage == "flow_evidence":
        states: Mapping[str, object] = run.coverage.get("states") or {}
        return _counts(
            {k: v for k, v in states.items() if k not in {"extracted", "not_applicable"}}
        )
    return {}


def _observation(
    stage: StageName,
    state: Literal["fresh", "stale", "missing", "blocked"],
    active: Any,
    latest: Any,
    reasons: Sequence[str],
) -> StageObservation:
    notes = list(reasons)
    if (
        state in {"stale", "missing"}
        and latest is not None
        and latest.outcome == "failed"
        and (active is None or latest.id != active.id)
    ):
        notes.append("LAST_ATTEMPT_FAILED")
    return StageObservation(
        state,
        active.id if active is not None else None,
        active.outcome if active is not None else None,
        active.completed_at if active is not None else None,
        tuple(dict.fromkeys(notes)),
        _gaps(stage, active) if active is not None else {},
    )


def _structure(services: PipelineServices, project: UUID, version: ProjectVersion) -> Any:
    current = services.structure.latest_analysis(project, version.id)
    if current is not None and current.outcome != "failed":
        return _observation("structure", "fresh", current, None, ())
    latest = services.structure.latest_attempt(project, version.id)
    if version.active_analysis_id is None:
        return _observation("structure", "missing", None, latest, ())
    active = services.structure.run(project, version.id, version.active_analysis_id)
    reason = (
        "STRUCTURAL_EVIDENCE_QUARANTINED"
        if active is not None and active.quarantined
        else "STRUCTURAL_CONTRACT_CHANGED"
    )
    return _observation("structure", "stale", active, latest, (reason,))


def _processing(services: PipelineServices, project: UUID, version: ProjectVersion) -> Any:
    status = services.processing.status(project, version.id)
    active, reasons = status.active_run, list(status.freshness_reasons)
    if active is not None and not reasons:
        # The native rule checks the files that were processed. Files skipped for want of
        # structure only appear when processing runs again over the newer analysis.
        structure = services.structure.latest_analysis(project, version.id)
        if structure is None or structure.id != active.structural_analysis_id:
            reasons.append("STRUCTURAL_AUTHORITY_CHANGED")
    state: Any = "missing" if active is None else "stale" if reasons else "fresh"
    return _observation("processing", state, active, status.latest_attempt, reasons)


def _embeddings(services: PipelineServices, project: UUID, version: ProjectVersion) -> Any:
    status = services.embeddings.status(project, version.id)
    state: Any
    reasons = list(status.freshness_reasons)
    if status.prepared:
        state, reasons = "fresh", []
    elif not status.model.available:
        state, reasons = "blocked", ["EMBEDDING_MODEL_UNAVAILABLE", *reasons]
    else:
        state = "missing" if status.active_run is None else "stale"
    if state == "missing":
        reasons = []
    return _observation("embeddings", state, status.active_run, status.latest_attempt, reasons)


def observe(
    services: PipelineServices, stage: StageName, project: UUID, version: ProjectVersion
) -> StageObservation:
    """Ask the stage's own service whether its active run is current for this snapshot."""
    value: StageObservation
    if stage == "snapshot":
        coverage = version.fingerprint_coverage
        usable = bool(version.canonical_root and not version.legacy_unverified)
        return StageObservation(
            "fresh" if usable else "stale",
            version.id,
            version.scan_status,
            version.scan_completed_at,
            () if usable else ("SNAPSHOT_LEGACY_UNVERIFIED",),
            _counts({"unavailable_files": coverage.unavailable_files}) if coverage else {},
        )
    if stage == "structure":
        value = _structure(services, project, version)
    elif stage == "processing":
        value = _processing(services, project, version)
    elif stage == "embeddings":
        value = _embeddings(services, project, version)
    else:
        status = getattr(services, stage).status(project, version.id)
        if stage in {"catalog", "architecture"}:
            active, latest = status.active_run, status.latest_attempt
        else:
            active, latest = status.active, status.latest
        state: Any = "missing" if active is None else status.freshness
        value = _observation(stage, state, active, latest, status.freshness_reasons)
    return value


def observe_all(
    services: PipelineServices, project: UUID, version: ProjectVersion | None
) -> dict[StageName, StageObservation]:
    if version is None:
        return {stage.name: MISSING for stage in STAGES}
    return {stage.name: observe(services, stage.name, project, version) for stage in STAGES}


# --------------------------------------------------------------------------- execution

_BUSY = (
    ScanBusyError,
    AnalysisBusyError,
    ProcessingBusyError,
    EmbeddingBusyError,
    SemanticCatalogBusyError,
    ArchitectureBusyError,
    FlowEvidenceBusyError,
    FlowBusyError,
)
_CONFLICT = (
    SnapshotConflictError,
    AnalysisConflictError,
    ProcessingConflictError,
    EmbeddingConflictError,
    SemanticCatalogConflictError,
    ArchitectureConflictError,
    FlowEvidenceConflictError,
    FlowConflictError,
    FlowInputsInconsistentError,
)
_PREREQUISITE = (
    CurrentContentUnavailableError,
    SemanticPrerequisiteError,
    SemanticCatalogRequiredError,
    SemanticCatalogStaleError,
    ArchitectureRequiredError,
    ArchitectureStaleError,
    FlowStructureRequiredError,
    FlowEvidenceRequiredError,
    FlowEvidenceStaleError,
    FlowRequiredError,
    FlowStaleError,
)


def classify(error: Exception) -> JobFailure | None:
    """Map a native error to a stable verdict, or None for an error nobody declared.

    Conflicts, stale inputs, validation, limits and unavailable features are final: repeating the
    same request cannot fix them. Messages are dropped because they may quote repository content.
    """
    if isinstance(error, JobFailure):
        return error
    if isinstance(error, _BUSY):
        return JobFailure("STAGE_BUSY", "busy")
    if isinstance(error, _CONFLICT):
        return JobFailure("JOB_INPUT_STALE")
    if isinstance(error, _PREREQUISITE):
        return JobFailure("PREREQUISITE_NOT_CURRENT")
    if isinstance(error, ProjectNotFoundError):
        return JobFailure("PROJECT_NOT_FOUND")
    if isinstance(error, SnapshotNotFoundError):
        return JobFailure("SNAPSHOT_NOT_FOUND")
    if isinstance(
        error, (InspectionError, ArchitectureBuildError, FlowBuildError, FlowEvidenceLimitError)
    ):
        return JobFailure(error.code)
    if isinstance(error, EmbeddingLimitError):
        return JobFailure("EMBEDDING_LIMIT")
    if isinstance(error, EmbeddingUnavailableError):
        return JobFailure("EMBEDDING_UNAVAILABLE", "retry")
    if isinstance(error, AnalysisUnavailableError):
        return JobFailure("STRUCTURE_UNAVAILABLE", "retry")
    if isinstance(error, (ProcessingUnavailableError, FlowEvidenceUnavailableError)):
        return JobFailure("SOURCE_READER_UNAVAILABLE")
    return None


def _version(services: PipelineServices, project: UUID, snapshot: UUID) -> ProjectVersion:
    version: ProjectVersion = services.snapshots.get(project, snapshot)
    return version


def _verify_inputs(
    services: PipelineServices,
    project: UUID,
    version: ProjectVersion,
    expected: Mapping[StageName, UUID],
) -> None:
    for name, run in expected.items():
        seen = observe(services, name, project, version)
        if seen.state != "fresh" or seen.run_id != run:
            raise JobFailure("JOB_INPUT_STALE")


_NATIVE: dict[StageName, Callable[[PipelineServices, UUID, UUID], Any]] = {
    "structure": lambda s, project, snapshot: s.structure.analyse(project, snapshot),
    "processing": lambda s, project, snapshot: s.processing.process(project, snapshot),
    "embeddings": lambda s, project, snapshot: s.embeddings.prepare(project, snapshot),
    "catalog": lambda s, project, snapshot: s.catalog.build(project, snapshot),
    "architecture": lambda s, project, snapshot: s.architecture.build(project, snapshot),
    "flow_evidence": lambda s, project, snapshot: s.flow_evidence.extract(project, snapshot),
    "flow": lambda s, project, snapshot: s.flow.build(project, snapshot),
}


def create_snapshot(
    services: PipelineServices, project: UUID, expected_latest: UUID | None, report: Report
) -> JobResult:
    if _latest_id(services, project) != expected_latest:
        raise JobFailure("JOB_INPUT_STALE")
    report("snapshot", "running")
    version: ProjectVersion = services.snapshots.create(project)
    if version.predecessor_id != expected_latest:
        raise JobFailure("JOB_INPUT_STALE")
    seen = observe(services, "snapshot", project, version)
    return JobResult(
        outcome="completed",
        references=(StageReference(stage="snapshot", id=version.id),),
        run_outcome=version.scan_status,
        gaps=dict(seen.gaps),
    )


def run_stage(
    services: PipelineServices,
    stage: StageName,
    project: UUID,
    snapshot: UUID,
    expected: Mapping[StageName, UUID],
    report: Report,
) -> JobResult:
    """Bring one stage up to date for exactly these inputs, or reuse a run that already is.

    Inputs are checked before and after: run ids are never reused, so equality on both sides means
    the native service read exactly the expected runs in between.
    """
    version = _version(services, project, snapshot)
    _verify_inputs(services, project, version, expected)
    seen = observe(services, stage, project, version)
    if seen.state == "blocked":
        raise JobFailure(seen.reasons[0] if seen.reasons else "STAGE_BLOCKED")
    outcome: Literal["completed", "already_current"] = "already_current"
    if seen.state != "fresh":
        report(stage, "running")
        run = _NATIVE[stage](services, project, snapshot)
        report(stage, "verifying")
        version = _version(services, project, snapshot)
        _verify_inputs(services, project, version, expected)
        seen = observe(services, stage, project, version)
        if seen.state != "fresh" or seen.run_id != run.id:
            coverage = getattr(run, "coverage", None) or {}
            raise JobFailure(
                "COVERAGE_LOSS_WITHHELD"
                if coverage.get("activation") == "withheld_limit_loss"
                else "STAGE_FAILED"
                if run.outcome == "failed"
                else "JOB_INPUT_STALE"
            )
        outcome = "completed"
    assert seen.run_id is not None
    return JobResult(
        outcome=outcome,
        references=(
            StageReference(stage=stage, id=seen.run_id),
            *(StageReference(stage=name, id=run_id) for name, run_id in expected.items()),
        ),
        run_outcome=seen.outcome,
        gaps=dict(seen.gaps),
    )


def _latest_id(services: PipelineServices, project: UUID) -> UUID | None:
    try:
        version: ProjectVersion = services.snapshots.latest(project)
    except SnapshotNotFoundError:
        return None
    return version.id


# --------------------------------------------------------------------------- use cases


@dataclass(frozen=True, slots=True)
class Ledger:
    project_id: UUID
    snapshot: ProjectVersion | None
    stages: Mapping[StageName, StageObservation]

    @property
    def next_stage(self) -> StageName | None:
        return next(
            (s.name for s in STAGES if not s.optional and self.stages[s.name].state != "fresh"),
            None,
        )


class PipelineService:
    def __init__(self, services: PipelineServices) -> None:
        self._services = services

    def _latest(self, project: UUID) -> ProjectVersion | None:
        try:
            version: ProjectVersion = self._services.snapshots.latest(project)
        except SnapshotNotFoundError:
            return None
        return version

    def ledger(self, project: UUID) -> Ledger:
        version = self._latest(project)
        return Ledger(project, version, observe_all(self._services, project, version))

    def plan(
        self,
        project: UUID,
        choice: Literal["auto", "new", "keep"] = "auto",
        *,
        include_embeddings: bool = False,
    ) -> tuple[PipelinePlan, RepositoryComparison | None]:
        """Decide what would run. Only ``auto`` reads the repository, and it stores nothing."""
        version = self._latest(project)
        observed = observe_all(self._services, project, version)
        usable = version is not None and observed["snapshot"].state == "fresh"
        comparison: RepositoryComparison | None = None
        resolved: SnapshotChoice
        if choice == "keep":
            if not usable:
                raise SnapshotRequiredError("There is no usable snapshot to keep.")
            resolved = "keep"
        elif choice == "auto" and usable:
            comparison = self._services.snapshots.compare(project)
            resolved = "keep" if comparison.unchanged else "new"
        else:
            resolved = "new"
        plan = plan_pipeline(
            project,
            version.id if version else None,
            resolved,
            observed,
            include_embeddings=include_embeddings,
        )
        return plan, comparison

    def confirm(
        self,
        project: UUID,
        digest: str,
        choice: SnapshotChoice,
        *,
        include_embeddings: bool = False,
    ) -> PipelinePlan:
        """Recompute the plan from current state and accept it only if it is the confirmed one."""
        plan, _ = self.plan(project, choice, include_embeddings=include_embeddings)
        if plan.digest != digest:
            raise PipelinePlanChangedError("The plan changed after it was shown.")
        if not plan.executable:
            raise PipelineBlockedError([s.name for s in plan.stages if s.action == "blocked"])
        return plan

    def execute(self, plan: PipelinePlan, report: Report) -> dict[StageName, JobResult]:
        """Run a confirmed plan in this process. Stops at the first failure of a required stage."""
        results: dict[StageName, JobResult] = {}
        observed = {stage.name: stage.observation for stage in plan.stages}
        snapshot = plan.snapshot_id
        for name in plan.to_run:
            if name == "snapshot":
                results[name] = create_snapshot(
                    self._services, plan.project_id, plan.snapshot_id, report
                )
                snapshot = results[name].references[0].id
                continue
            assert snapshot is not None
            expected: dict[StageName, UUID] = {}
            for item in STAGE_BY_NAME[name].inputs:
                run = results[item].references[0].id if item in results else observed[item].run_id
                if run is not None:
                    expected[item] = run
            results[name] = run_stage(
                self._services, name, plan.project_id, snapshot, expected, report
            )
        return results
