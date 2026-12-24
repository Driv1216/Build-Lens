"""Background execution of an approved verification batch.

One ``verification.shard`` job runs each check and one ``verification.combine`` job settles the
batch after every shard has finished, whatever its outcome. The jobs commit in the transaction that
starts the batch. Shards run one at a time while the ``vm`` class has capacity one: a batch
survives the API and the worker, but it is not faster than running its checks in sequence.
"""

from __future__ import annotations

from dataclasses import dataclass
from time import monotonic
from typing import Any
from uuid import UUID, uuid5

from buildlens.application.build_verification import VerificationEngine
from buildlens.application.jobs import (
    Group,
    JobCancelledError,
    JobContext,
    JobFailure,
    JobService,
)
from buildlens.application.tools import ToolError, Work
from buildlens.domain.build_verification_session import VerificationSession
from buildlens.domain.jobs import (
    Job,
    JobClass,
    JobKind,
    JobPayload,
    JobRequest,
    JobResult,
    VerificationCombine,
    VerificationShard,
)
from buildlens.domain.source import digest

# A check that declares more than this is refused when the batch is requested.
SHARD_SECONDS = 3600


def batch_requests(state: VerificationSession) -> tuple[JobRequest, ...]:
    """The jobs of one pending batch. A shard's job id is its pinned execution id."""
    batch = state.pending_batch
    if batch is None:
        raise ToolError("VERIFICATION_BATCH_CHANGED", "conflict")
    shards = tuple(
        JobRequest(
            request=shard.execution,
            payload=VerificationShard(
                kind="verification.shard",
                run=state.run,
                session=state.id,
                batch=batch.id,
                check=shard.check,
                execution=shard.execution,
                scope_digest=state.scope_digest,
            ),
        )
        for shard in batch.shards
    )
    combine = JobRequest(
        request=uuid5(batch.id, "verification.combine"),
        payload=VerificationCombine(
            kind="verification.combine",
            run=state.run,
            session=state.id,
            batch=batch.id,
            generation=state.generation,
        ),
        after=tuple(item.request for item in shards),
        dependency_policy="settled",
    )
    return (*shards, combine)


def submit_batch(
    engine: VerificationEngine,
    jobs: JobService,
    project: UUID,
    run: UUID,
    session: UUID,
    generation: int,
    request: UUID,
) -> tuple[VerificationSession, tuple[Job, ...]]:
    """Reserve the batch and queue its jobs in one transaction. Repeating it returns both."""
    group = Group(request, digest(["verification-batch.v1", str(run), str(session), generation]))
    jobs.replay(project, group)  # Refuses disabled jobs and a reused id before anything is charged.

    def publish(transaction: Any, state: VerificationSession) -> None:
        jobs.submit_within(transaction, project, batch_requests(state), group)

    state = engine.begin_batch(
        project,
        run,
        session,
        generation,
        request,
        deadline_seconds=SHARD_SECONDS,
        publish=publish,
    )
    return state, jobs.replay(project, group)


def _failure(error: ToolError, context: JobContext, *, repeatable: bool) -> Exception:
    if error.outcome == "cancelled" and context.stopping.is_set():
        return JobCancelledError()
    if error.outcome == "busy":
        return JobFailure(error.code, "busy")
    retry = repeatable and error.outcome in {"unavailable", "timeout"}
    return JobFailure(error.code, "retry" if retry else "dead")


@dataclass(frozen=True, slots=True)
class ShardHandler:
    """One attempt: an execution that started cannot start again, so a lost one stays missing."""

    kind: JobKind = "verification.shard"
    job_class: JobClass = "vm"
    max_attempts: int = 1
    timeout: float = SHARD_SECONDS + 600

    def execute(self, project: UUID, payload: JobPayload, context: JobContext) -> JobResult:
        if not isinstance(payload, VerificationShard):
            raise JobFailure("JOB_PAYLOAD_INVALID")
        try:
            receipt = context.services.verification(project).record_shard(
                project,
                payload.run,
                payload.session,
                payload.batch,
                payload.check,
                payload.execution,
                payload.scope_digest,
                Work(monotonic() + SHARD_SECONDS + 300, cancelled=context.stopping),
            )
        except ToolError as error:
            raise _failure(error, context, repeatable=False) from error
        return JobResult(outcome="completed", run_outcome=receipt.outcome)


@dataclass(frozen=True, slots=True)
class CombineHandler:
    """Safe to repeat: the settlement is idempotent under this batch's request id."""

    kind: JobKind = "verification.combine"
    job_class: JobClass = "vm"
    max_attempts: int = 5
    timeout: float = 900

    def execute(self, project: UUID, payload: JobPayload, context: JobContext) -> JobResult:
        if not isinstance(payload, VerificationCombine):
            raise JobFailure("JOB_PAYLOAD_INVALID")
        try:
            state = context.services.verification(project).combine(
                project,
                payload.run,
                payload.session,
                payload.batch,
                payload.generation,
                uuid5(payload.batch, "verification.combine"),
            )
        except ToolError as error:
            raise _failure(error, context, repeatable=True) from error
        return JobResult(
            outcome="completed", run_outcome=state.report.status if state.report else None
        )
