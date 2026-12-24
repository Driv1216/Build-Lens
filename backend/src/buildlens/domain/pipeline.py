"""The explicit onboarding pipeline: stage order and a pure plan over observed freshness.

A plan states what would run and why. It never runs anything, and its digest is what an operator
confirms. Paid and external work (semantic generation, Ask, reviews, integrations) is not part of
the pipeline. Embeddings are local but optional: they are planned only when requested, and nothing
else ever waits for them.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from uuid import UUID

from buildlens.domain.source import digest

PLAN_CONTRACT = "pipeline-plan.v1"
LEDGER_CONTRACT = "pipeline-ledger.v1"

StageName = Literal[
    "snapshot",
    "structure",
    "processing",
    "embeddings",
    "catalog",
    "architecture",
    "flow_evidence",
    "flow",
]
StageState = Literal["fresh", "stale", "missing", "blocked"]
StageAction = Literal["run", "skip", "blocked"]
SnapshotChoice = Literal["new", "keep"]


@dataclass(frozen=True, slots=True)
class Stage:
    name: StageName
    requires: tuple[StageName, ...]
    # The runs whose identity the stage captures when it publishes.
    inputs: tuple[StageName, ...]
    optional: bool = False


STAGES: tuple[Stage, ...] = (
    Stage("snapshot", (), ()),
    Stage("structure", ("snapshot",), ()),
    Stage("processing", ("structure",), ("structure",)),
    Stage("embeddings", ("processing",), ("processing",), optional=True),
    Stage("catalog", ("processing",), ("structure", "processing")),
    Stage("architecture", ("catalog",), ("catalog",)),
    Stage("flow_evidence", ("structure",), ("structure",)),
    Stage("flow", ("architecture", "flow_evidence"), ("catalog", "architecture", "flow_evidence")),
)
STAGE_BY_NAME: Mapping[StageName, Stage] = {stage.name: stage for stage in STAGES}


@dataclass(frozen=True, slots=True)
class StageObservation:
    """What the native freshness check of one stage says about the pinned snapshot.

    ``blocked`` means the stage cannot run even after everything before it has run.
    """

    state: StageState
    run_id: UUID | None = None
    outcome: str | None = None
    completed_at: datetime | None = None
    reasons: tuple[str, ...] = ()
    gaps: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PlannedStage:
    name: StageName
    action: StageAction
    observation: StageObservation
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PipelinePlan:
    project_id: UUID
    snapshot_id: UUID | None
    snapshot_choice: SnapshotChoice
    include_embeddings: bool
    stages: tuple[PlannedStage, ...]

    @property
    def to_run(self) -> tuple[StageName, ...]:
        return tuple(stage.name for stage in self.stages if stage.action == "run")

    @property
    def executable(self) -> bool:
        """False when a required stage is blocked; an unavailable optional stage never blocks."""
        return not any(
            stage.action == "blocked" and not STAGE_BY_NAME[stage.name].optional
            for stage in self.stages
        )

    @property
    def digest(self) -> str:
        return digest(
            {
                "contract": PLAN_CONTRACT,
                "project": str(self.project_id),
                "snapshot": str(self.snapshot_id) if self.snapshot_id else None,
                "snapshot_choice": self.snapshot_choice,
                "include_embeddings": self.include_embeddings,
                "stages": [
                    [
                        stage.name,
                        stage.action,
                        str(stage.observation.run_id) if stage.observation.run_id else None,
                    ]
                    for stage in self.stages
                ],
            }
        )


def plan_pipeline(
    project_id: UUID,
    snapshot_id: UUID | None,
    snapshot_choice: SnapshotChoice,
    observed: Mapping[StageName, StageObservation],
    *,
    include_embeddings: bool = False,
) -> PipelinePlan:
    """Decide, in order, what must run. Rerunning a stage reruns everything that captured it."""
    if snapshot_choice == "keep" and snapshot_id is None:
        raise ValueError("There is no snapshot to keep.")
    actions: dict[StageName, StageAction] = {}
    planned: list[PlannedStage] = []
    for stage in STAGES:
        value = observed[stage.name]
        reasons = value.reasons
        action: StageAction
        if stage.name == "snapshot":
            action = (
                "skip"
                if snapshot_choice == "keep"
                else "blocked"
                if value.state == "blocked"
                else "run"
            )
        elif stage.optional and not include_embeddings:
            action, reasons = "skip", ("NOT_REQUESTED",)
        elif any(actions[name] == "blocked" for name in stage.requires):
            action, reasons = "blocked", ("UPSTREAM_BLOCKED",)
        elif value.state == "blocked":
            action = "blocked"
        elif any(actions[name] == "run" for name in stage.requires):
            action, reasons = "run", tuple(dict.fromkeys((*reasons, "UPSTREAM_PLANNED")))
        else:
            action = "skip" if value.state == "fresh" else "run"
        actions[stage.name] = action
        planned.append(PlannedStage(stage.name, action, value, reasons))
    return PipelinePlan(
        project_id, snapshot_id, snapshot_choice, include_embeddings, tuple(planned)
    )


def waiting_on(
    stage: Stage, observed: Mapping[StageName, StageObservation]
) -> tuple[StageName, ...]:
    """The required stages that must become fresh before this one can run."""
    return tuple(name for name in stage.requires if observed[name].state != "fresh")
