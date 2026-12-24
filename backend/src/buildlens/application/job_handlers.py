"""Job handlers: each one calls exactly one existing native operation with the same prerequisites.

Handlers reconcile native state before they work, so running one twice publishes at most one
current run. Operator-gated actions are absent by construction; see ``domain/jobs.py``.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from buildlens.application.jobs import JobContext, JobFailure, JobRegistry
from buildlens.application.pipeline import create_snapshot, run_stage
from buildlens.application.verification_jobs import CombineHandler, ShardHandler
from buildlens.domain.jobs import (
    STAGE_KINDS,
    JobClass,
    JobKind,
    JobPayload,
    JobResult,
    ProjectBuild,
    SnapshotCreate,
)
from buildlens.domain.pipeline import STAGE_BY_NAME, StageName


def _merge(expected: dict[StageName, UUID], stage: StageName, run: UUID) -> None:
    if expected.setdefault(stage, run) != run:
        raise JobFailure("JOB_INPUT_STALE")


@dataclass(frozen=True, slots=True)
class SnapshotHandler:
    kind: JobKind = "snapshot.create"
    job_class: JobClass = "structural"
    max_attempts: int = 1
    timeout: float = 900

    def execute(self, project: UUID, payload: JobPayload, context: JobContext) -> JobResult:
        if not isinstance(payload, SnapshotCreate):
            raise JobFailure("JOB_PAYLOAD_INVALID")
        return create_snapshot(context.services, project, payload.expected_latest, context.progress)


@dataclass(frozen=True, slots=True)
class StageHandler:
    stage: StageName
    job_class: JobClass
    timeout: float
    max_attempts: int = 3

    @property
    def kind(self) -> JobKind:
        return STAGE_KINDS[self.stage]

    def execute(self, project: UUID, payload: JobPayload, context: JobContext) -> JobResult:
        if not isinstance(payload, ProjectBuild) or payload.kind != self.kind:
            raise JobFailure("JOB_PAYLOAD_INVALID")
        snapshot = payload.snapshot
        if payload.snapshot_from is not None:
            source = context.parents.get(payload.snapshot_from)
            if source is None:
                raise JobFailure("JOB_INPUT_STALE")
            snapshot = next(item.id for item in source.references if item.stage == "snapshot")
        assert snapshot is not None
        # Pins: what the plan saw as current, plus what each parent job produced and verified.
        inputs = STAGE_BY_NAME[self.stage].inputs
        expected: dict[StageName, UUID] = {}
        for pin in payload.expected_inputs:
            _merge(expected, pin.stage, pin.id)
        for parent in context.parents.values():
            for reference in parent.references:
                if reference.stage in inputs:
                    _merge(expected, reference.stage, reference.id)
        return run_stage(
            context.services, self.stage, project, snapshot, expected, context.progress
        )


def native_registry() -> JobRegistry:
    """The closed registry. Timeouts bound a stuck attempt; services keep their own deadlines."""
    return JobRegistry(
        (
            SnapshotHandler(),
            StageHandler("structure", "structural", 900),
            StageHandler("processing", "structural", 900),
            StageHandler("flow_evidence", "structural", 900),
            StageHandler("embeddings", "local_ml", 1800),
            StageHandler("catalog", "database", 1800),
            StageHandler("architecture", "database", 1800),
            StageHandler("flow", "database", 1800),
            ShardHandler(),
            CombineHandler(),
        )
    )
