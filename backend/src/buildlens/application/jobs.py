"""Job queue ports, the closed handler registry and operator use cases (Stage 39)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from threading import Event
from typing import Any, Literal, Protocol, get_args
from uuid import UUID, uuid5

from buildlens.domain.jobs import (
    STAGE_KINDS,
    VERIFICATION_KINDS,
    Claim,
    Job,
    JobClass,
    JobEvent,
    JobKind,
    JobPage,
    JobPayload,
    JobRequest,
    JobResult,
    JobState,
    ProjectBuild,
    Settlement,
    SnapshotCreate,
    StageReference,
    WorkerReport,
)
from buildlens.domain.pipeline import STAGE_BY_NAME, PipelinePlan, StageName
from buildlens.domain.source import digest


class JobNotFoundError(Exception):
    pass


class JobConflictError(Exception):
    """A request the queue refuses. ``code`` is stable and safe to show."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class JobLimitError(Exception):
    pass


class JobsDisabledError(Exception):
    pass


class JobLeaseLostError(Exception):
    """This attempt no longer owns the job, so nothing it did may be committed."""


class JobCancelledError(Exception):
    """The operator asked the running job to stop, observed at a commit."""


class JobFailure(Exception):
    """A handler's own verdict: a stable code, and whether another attempt could help."""

    def __init__(self, code: str, disposition: Literal["dead", "retry", "busy"] = "dead") -> None:
        super().__init__(code)
        self.code = code
        self.disposition = disposition


Heartbeat = Literal["live", "cancel_requested", "lost"]


@dataclass(frozen=True, slots=True)
class JobSpec:
    """A request resolved against the registry."""

    request: JobRequest
    job_class: JobClass
    max_attempts: int


@dataclass(frozen=True, slots=True)
class Group:
    """Jobs submitted together. ``exclusive`` allows one unfinished group per project."""

    id: UUID
    fingerprint: str
    exclusive: bool = False


class JobStore(Protocol):
    def enqueue(
        self, project: UUID, specs: Sequence[JobSpec], group: Group | None, max_pending: int
    ) -> tuple[Job, ...]: ...
    def enqueue_within(
        self,
        transaction: Any,
        project: UUID,
        specs: Sequence[JobSpec],
        group: Group | None,
        max_pending: int,
    ) -> tuple[Job, ...]:
        """``enqueue`` inside the caller's open transaction, so both commit or neither does."""
        ...

    def group(self, project: UUID, group: Group) -> tuple[Job, ...]: ...
    def get(self, project: UUID, job: UUID) -> Job: ...
    def page(
        self,
        project: UUID,
        *,
        state: JobState | None,
        kind: JobKind | None,
        group: UUID | None,
        cursor: int | None,
        limit: int,
    ) -> JobPage: ...
    def unfinished(self, project: UUID) -> tuple[Job, ...]: ...
    def events(self, project: UUID, job: UUID, after: int, limit: int) -> tuple[JobEvent, ...]: ...
    def cancel(self, project: UUID, job: UUID, request: UUID) -> Job: ...
    def retry(self, project: UUID, job: UUID, request: UUID, fingerprint: str) -> Job: ...
    def workers(self) -> WorkerReport: ...


class WorkerStore(Protocol):
    def register(
        self, worker: UUID, classes: frozenset[JobClass], version: str, structural_capacity: int
    ) -> dict[JobClass, int]: ...
    def seen(self, worker: UUID, *, draining: bool = False, stopped: bool = False) -> None: ...
    def claim(self, worker: UUID, job_class: JobClass, ttl: float) -> Claim | None: ...
    def heartbeat(self, claim: Claim, ttl: float) -> Heartbeat: ...
    def progress(self, claim: Claim, stage: str, step: str) -> None: ...
    def parents(self, claim: Claim) -> tuple[tuple[UUID, JobResult], ...]: ...
    def settle(self, claim: Claim, outcome: Settlement) -> None: ...
    def reap(self, limit: int = 100) -> int: ...
    def runnable(self, classes: frozenset[JobClass]) -> int: ...


class JobContext(Protocol):
    """What a handler may use. ``services`` write only while the attempt still owns the job."""

    @property
    def services(self) -> Any: ...
    @property
    def parents(self) -> Mapping[UUID, JobResult]: ...
    @property
    def stopping(self) -> Event:
        """Set once this attempt was cancelled, timed out, abandoned or lost its lease."""
        ...

    def progress(self, stage: str, step: str) -> None: ...


class JobHandler(Protocol):
    @property
    def kind(self) -> JobKind: ...
    @property
    def job_class(self) -> JobClass: ...
    @property
    def max_attempts(self) -> int: ...
    @property
    def timeout(self) -> float: ...
    def execute(self, project: UUID, payload: JobPayload, context: JobContext) -> JobResult: ...


class JobRegistry:
    """The complete list of what a worker can do; unknown or duplicate kinds fail at startup."""

    def __init__(self, handlers: Sequence[JobHandler]) -> None:
        known = set(get_args(JobKind))
        self._handlers: dict[str, JobHandler] = {}
        for handler in handlers:
            if handler.kind not in known:
                raise ValueError(f"Unknown job kind {handler.kind!r}")
            if handler.kind in self._handlers:
                raise ValueError(f"Duplicate job kind {handler.kind!r}")
            if not 1 <= handler.max_attempts <= 5 or handler.timeout <= 0:
                raise ValueError(f"Invalid limits for job kind {handler.kind!r}")
            self._handlers[handler.kind] = handler

    @property
    def kinds(self) -> frozenset[str]:
        return frozenset(self._handlers)

    @property
    def classes(self) -> frozenset[JobClass]:
        return frozenset(handler.job_class for handler in self._handlers.values())

    def handler(self, kind: str) -> JobHandler:
        try:
            return self._handlers[kind]
        except KeyError:
            raise JobFailure("JOB_KIND_UNSUPPORTED") from None

    def spec(self, request: JobRequest) -> JobSpec:
        handler = self.handler(request.payload.kind)
        return JobSpec(request, handler.job_class, handler.max_attempts)


def pipeline_requests(plan: PipelinePlan, group: UUID) -> tuple[JobRequest, ...]:
    """One job per planned stage. Ids derive from the group, so a replay names the same jobs.

    Each job pins the snapshot and every input run the plan saw as current; inputs produced inside
    the group are pinned later, by the result of the parent job.
    """
    running = set(plan.to_run)
    observed = {stage.name: stage.observation for stage in plan.stages}
    ids: dict[StageName, UUID] = {name: uuid5(group, name) for name in running}
    requests: list[JobRequest] = []
    for name in plan.to_run:
        payload: JobPayload
        stage = STAGE_BY_NAME[name]
        parents = [ids[required] for required in stage.requires if required in running]
        if name == "snapshot":
            payload = SnapshotCreate(kind="snapshot.create", expected_latest=plan.snapshot_id)
        else:
            fresh = "snapshot" not in running
            if not fresh and ids["snapshot"] not in parents:
                parents.append(ids["snapshot"])
            payload = ProjectBuild(
                kind=STAGE_KINDS[name],
                snapshot=plan.snapshot_id if fresh else None,
                snapshot_from=None if fresh else ids["snapshot"],
                expected_inputs=tuple(
                    StageReference(stage=item, id=run)
                    for item in stage.inputs
                    if item not in running and (run := observed[item].run_id) is not None
                ),
            )
        requests.append(JobRequest(request=ids[name], payload=payload, after=tuple(parents)))
    return tuple(requests)


class JobService:
    """Operator use cases. Enqueueing is refused while jobs are disabled; reading, cancelling and
    the readiness ledger stay available so existing work can always be inspected and stopped."""

    def __init__(
        self, store: JobStore, registry: JobRegistry, *, enabled: bool, max_pending: int
    ) -> None:
        self.store, self._registry = store, registry
        self.enabled, self._max_pending = enabled, max_pending

    def _require_enabled(self) -> None:
        if not self.enabled:
            raise JobsDisabledError("Background jobs are disabled (BUILDLENS_JOBS_ENABLED).")

    def submit(self, project: UUID, request: JobRequest) -> Job:
        self._require_enabled()
        if request.payload.kind in VERIFICATION_KINDS:
            raise JobConflictError(
                "JOB_KIND_NOT_SUBMITTABLE", "Verification jobs are created by a Build batch."
            )
        return self.store.enqueue(
            project, (self._registry.spec(request),), None, self._max_pending
        )[0]

    @staticmethod
    def pipeline_group(request: UUID, plan_digest: str) -> Group:
        return Group(request, digest(["pipeline-group.v1", plan_digest]), exclusive=True)

    def replay(self, project: UUID, group: Group) -> tuple[Job, ...]:
        """The jobs an identical earlier request created, or nothing."""
        self._require_enabled()
        return self.store.group(project, group)

    def submit_pipeline(self, plan: PipelinePlan, group: Group) -> tuple[Job, ...]:
        self._require_enabled()
        specs = [self._registry.spec(item) for item in pipeline_requests(plan, group.id)]
        if not specs:
            return ()
        return self.store.enqueue(plan.project_id, specs, group, self._max_pending)

    def submit_within(
        self, transaction: Any, project: UUID, requests: Sequence[JobRequest], group: Group
    ) -> tuple[Job, ...]:
        self._require_enabled()
        specs = [self._registry.spec(item) for item in requests]
        return self.store.enqueue_within(transaction, project, specs, group, self._max_pending)

    def cancel(self, project: UUID, job: UUID, request: UUID) -> Job:
        return self.store.cancel(project, job, request)

    def retry(self, project: UUID, job: UUID, request: UUID, fingerprint: str) -> Job:
        self._require_enabled()
        return self.store.retry(project, job, request, fingerprint)
