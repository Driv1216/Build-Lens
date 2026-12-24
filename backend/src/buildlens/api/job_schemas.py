"""HTTP shapes for the pipeline and job routes; documented in docs/BACKGROUND_JOBS.md."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from buildlens.application.pipeline import Ledger
from buildlens.application.snapshots import RepositoryComparison
from buildlens.domain.jobs import (
    STAGE_KINDS,
    VERIFICATION_KINDS,
    Fingerprint,
    Job,
    JobEvent,
    JobState,
    WaitingReason,
)
from buildlens.domain.pipeline import (
    LEDGER_CONTRACT,
    PLAN_CONTRACT,
    STAGES,
    PipelinePlan,
    SnapshotChoice,
    StageAction,
    StageName,
    StageState,
    waiting_on,
)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PlanRequest(Input):
    snapshot: Literal["auto", "new", "keep"] = "auto"
    include_embeddings: bool = False


class PipelineRunRequest(Input):
    request: UUID
    digest: Fingerprint
    snapshot: SnapshotChoice
    include_embeddings: bool = False


class CancelRequest(Input):
    request: UUID


class RetryRequest(Input):
    request: UUID
    fingerprint: Fingerprint


class LedgerSnapshot(BaseModel):
    id: UUID
    sequence: int
    scan_completed_at: datetime | None
    scan_status: str | None
    branch: str | None
    head_commit: str | None
    dirty: bool | None


class StageJob(BaseModel):
    id: UUID
    state: JobState
    waiting_reason: WaitingReason | None


class LedgerStage(BaseModel):
    stage: StageName
    optional: bool
    state: StageState
    run_id: UUID | None
    outcome: str | None
    completed_at: datetime | None
    reasons: list[str]
    gaps: dict[str, int]
    requires: list[StageName]
    waiting_on: list[StageName]
    job: StageJob | None


class LedgerResponse(BaseModel):
    contract: str = LEDGER_CONTRACT
    project_id: UUID
    snapshot: LedgerSnapshot | None
    ready: bool
    next_stage: StageName | None
    stages: list[LedgerStage]
    jobs_enabled: bool
    active_group: UUID | None


class PlanStage(BaseModel):
    stage: StageName
    action: StageAction
    state: StageState
    reasons: list[str]
    run_id: UUID | None


class RepositoryView(BaseModel):
    unchanged: bool
    reasons: list[str]
    added: int
    changed: int
    removed: int
    uncompared: int
    git_changed: bool


class PlanResponse(BaseModel):
    contract: str = PLAN_CONTRACT
    project_id: UUID
    snapshot_id: UUID | None
    snapshot: SnapshotChoice
    include_embeddings: bool
    digest: Fingerprint
    executable: bool
    runs: int
    stages: list[PlanStage]
    repository: RepositoryView | None


class PipelineRunResponse(BaseModel):
    group: UUID
    jobs: list[Job]


class EventPage(BaseModel):
    items: list[JobEvent]


def ledger_response(ledger: Ledger, jobs: Sequence[Job], jobs_enabled: bool) -> LedgerResponse:
    """Join the native readiness with unfinished jobs; a job never changes a stage's state."""
    current: Mapping[str, Job] = {job.kind: job for job in jobs}
    version = ledger.snapshot
    git = version.git_metadata if version else None
    stages = []
    for stage in STAGES:
        seen, job = ledger.stages[stage.name], current.get(STAGE_KINDS[stage.name])
        stages.append(
            LedgerStage(
                stage=stage.name,
                optional=stage.optional,
                state=seen.state,
                run_id=seen.run_id,
                outcome=seen.outcome,
                completed_at=seen.completed_at,
                reasons=list(seen.reasons),
                gaps=dict(seen.gaps),
                requires=list(stage.requires),
                waiting_on=list(waiting_on(stage, ledger.stages)),
                job=StageJob(id=job.id, state=job.state, waiting_reason=job.waiting_reason)
                if job
                else None,
            )
        )
    return LedgerResponse(
        project_id=ledger.project_id,
        snapshot=LedgerSnapshot(
            id=version.id,
            sequence=version.sequence,
            scan_completed_at=version.scan_completed_at,
            scan_status=version.scan_status,
            branch=git.branch if git else None,
            head_commit=git.head_commit if git else None,
            dirty=git.dirty if git else None,
        )
        if version
        else None,
        ready=ledger.next_stage is None,
        next_stage=ledger.next_stage,
        stages=stages,
        jobs_enabled=jobs_enabled,
        active_group=next(
            (job.group for job in jobs if job.group and job.kind not in VERIFICATION_KINDS), None
        ),
    )


def plan_response(plan: PipelinePlan, seen: RepositoryComparison | None) -> PlanResponse:
    return PlanResponse(
        project_id=plan.project_id,
        snapshot_id=plan.snapshot_id,
        snapshot=plan.snapshot_choice,
        include_embeddings=plan.include_embeddings,
        digest=plan.digest,
        executable=plan.executable,
        runs=len(plan.to_run),
        stages=[
            PlanStage(
                stage=item.name,
                action=item.action,
                state=item.observation.state,
                reasons=list(item.reasons),
                run_id=item.observation.run_id,
            )
            for item in plan.stages
        ],
        repository=RepositoryView(
            unchanged=seen.unchanged,
            reasons=list(seen.reasons),
            added=seen.added,
            changed=seen.changed,
            removed=seen.removed,
            uncompared=seen.uncompared,
            git_changed=seen.git_changed,
        )
        if seen
        else None,
    )
