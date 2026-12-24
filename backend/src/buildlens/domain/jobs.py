"""Durable background job contracts (Stage 39).

A job queues one existing, explicit, local operation. It adds no authority: the payloads carry no
confirmation, decision, ticket or secret field and reject unknown ones, and the kinds below are the
complete list of what a worker may do. Verification jobs run checks of a batch that was approved
before they existed, and the engine checks that approval again. Approving, applying, rolling back,
sending, publishing and generating are operator actions and have no job kind.

Execution is at least once. A lease, a fence and a commit guard decide whose result is published.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from buildlens.domain.pipeline import StageName
from buildlens.domain.source import digest

JOB_CONTRACT = "background-job.v1"
MAX_PARENTS = 128

JobKind = Literal[
    "snapshot.create",
    "structure.analyze",
    "content.process",
    "embeddings.prepare",
    "catalog.build",
    "architecture.build",
    "flow.evidence",
    "flow.build",
    "verification.shard",
    "verification.combine",
]
BuildKind = Literal[
    "structure.analyze",
    "content.process",
    "embeddings.prepare",
    "catalog.build",
    "architecture.build",
    "flow.evidence",
    "flow.build",
]
JobClass = Literal["structural", "database", "local_ml", "vm"]
JobState = Literal[
    "blocked", "ready", "running", "succeeded", "dead", "cancelled", "dependency_failed"
]
DependencyPolicy = Literal["succeeded", "settled"]
WaitingReason = Literal["dependencies", "backoff", "no_worker", "capacity", "queued"]
Fingerprint = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Code = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]{0,79}$")]

TERMINAL: frozenset[JobState] = frozenset({"succeeded", "dead", "cancelled", "dependency_failed"})
# An interrupted attempt of these kinds has no proven idempotent replay: never rerun it silently.
UNREPEATABLE: frozenset[JobKind] = frozenset({"snapshot.create"})

# Only the operator-authorized Build route creates these, together with the approved batch.
VERIFICATION_KINDS: frozenset[JobKind] = frozenset({"verification.shard", "verification.combine"})

STAGE_KINDS: dict[StageName, JobKind] = {
    "snapshot": "snapshot.create",
    "structure": "structure.analyze",
    "processing": "content.process",
    "embeddings": "embeddings.prepare",
    "catalog": "catalog.build",
    "architecture": "architecture.build",
    "flow_evidence": "flow.evidence",
    "flow": "flow.build",
}


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class StageReference(Contract):
    """One retained run: which stage produced it and its id."""

    stage: StageName
    id: UUID


class SnapshotCreate(Contract):
    kind: Literal["snapshot.create"]
    # The latest snapshot the requester saw; a different one makes the job stale.
    expected_latest: UUID | None


class ProjectBuild(Contract):
    """Build one stage for exactly one snapshot, optionally only from exactly these inputs."""

    kind: BuildKind
    snapshot: UUID | None = None
    snapshot_from: UUID | None = None
    expected_inputs: tuple[StageReference, ...] = Field(default=(), max_length=8)

    @model_validator(mode="after")
    def one_snapshot_source(self) -> Self:
        if (self.snapshot is None) == (self.snapshot_from is None):
            raise ValueError("Give exactly one of snapshot and snapshot_from.")
        if len({item.stage for item in self.expected_inputs}) != len(self.expected_inputs):
            raise ValueError("Expected inputs must name distinct stages.")
        return self


class VerificationShard(Contract):
    """Run one check of a batch the operator already approved, under its pinned execution id."""

    kind: Literal["verification.shard"]
    run: UUID
    session: UUID
    batch: UUID
    check: Fingerprint
    execution: UUID
    scope_digest: Fingerprint


class VerificationCombine(Contract):
    """Settle a batch once its shards have finished, including when some failed."""

    kind: Literal["verification.combine"]
    run: UUID
    session: UUID
    batch: UUID
    generation: int = Field(ge=0)


JobPayload = Annotated[
    SnapshotCreate | ProjectBuild | VerificationShard | VerificationCombine,
    Field(discriminator="kind"),
]


class JobRequest(Contract):
    """A submission. ``request`` is chosen by the client and becomes the job id."""

    contract: Literal["background-job.v1"] = "background-job.v1"
    request: UUID
    payload: JobPayload
    after: tuple[UUID, ...] = Field(default=(), max_length=MAX_PARENTS)
    dependency_policy: DependencyPolicy = "succeeded"

    @model_validator(mode="after")
    def consistent_parents(self) -> Self:
        if len(set(self.after)) != len(self.after) or self.request in self.after:
            raise ValueError("Dependencies must be distinct and must not include the job itself.")
        source = getattr(self.payload, "snapshot_from", None)
        if source is not None and source not in self.after:
            raise ValueError("The job named by snapshot_from must also be a dependency.")
        return self

    @property
    def fingerprint(self) -> str:
        return digest(self.model_dump(mode="json", exclude={"request"}))


class JobResult(Contract):
    """``references`` name the produced run first, then the exact inputs it was checked against."""

    outcome: Literal["completed", "already_current"]
    references: tuple[StageReference, ...] = Field(default=(), max_length=8)
    run_outcome: str | None = Field(default=None, max_length=32)
    gaps: dict[str, int] = Field(default_factory=dict)


class Job(Contract):
    project_id: UUID
    id: UUID
    group: UUID | None
    kind: JobKind
    job_class: JobClass
    state: JobState
    waiting_reason: WaitingReason | None = None
    payload: JobPayload
    fingerprint: Fingerprint
    after: tuple[UUID, ...] = ()
    dependency_policy: DependencyPolicy
    attempt: int
    max_attempts: int
    cancel_requested: bool
    result: JobResult | None
    error_code: str | None
    created_at: datetime
    run_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    expires_at: datetime


class JobPage(Contract):
    items: tuple[Job, ...]
    next_cursor: str | None


class JobEvent(Contract):
    sequence: int
    kind: Literal[
        "submitted",
        "claimed",
        "progress",
        "rescheduled",
        "cancel_requested",
        "retried",
        "settled",
    ]
    attempt: int
    detail: dict[str, str | int | None]
    at: datetime


class WorkerView(Contract):
    id: UUID
    classes: tuple[JobClass, ...]
    version: str
    started_at: datetime
    seen_at: datetime
    draining: bool
    live: bool


class ClassView(Contract):
    name: JobClass
    capacity: int
    running: int
    ready: int
    live_workers: int


class WorkerReport(Contract):
    workers: tuple[WorkerView, ...]
    classes: tuple[ClassView, ...]


class Claim(Contract):
    """One leased attempt. Every later write must match ``worker`` and ``fence``."""

    project_id: UUID
    id: UUID
    kind: str
    job_class: JobClass
    contract: str
    payload: dict[str, object]
    worker: UUID
    fence: int
    attempt: int
    max_attempts: int


class Settlement(Contract):
    """What an attempt reports. ``busy`` reschedules without consuming the attempt."""

    kind: Literal["succeeded", "retry", "busy", "dead", "cancelled"]
    result: JobResult | None = None
    code: Code | None = None

    @model_validator(mode="after")
    def complete(self) -> Self:
        if (self.kind == "succeeded") != (self.result is not None):
            raise ValueError("Exactly a succeeded attempt carries a result.")
        if self.kind in {"retry", "busy", "dead"} and self.code is None:
            raise ValueError("A failed attempt needs a stable code.")
        return self
