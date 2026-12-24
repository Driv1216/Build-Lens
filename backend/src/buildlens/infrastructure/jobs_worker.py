"""The background worker: a separate process that leases and runs registered jobs (Stage 39).

One thread per class slot runs jobs; one supervisor thread, on its own database connections, renews
leases, reaps expired ones and reports liveness, so a long computation cannot starve the lease.
Work is mostly CPU-bound Python, so slots add isolation and independent progress, not a linear
speed-up. A lost lease never stops a thread; it stops anything that thread would still commit.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from threading import Event, Lock, Thread
from typing import Any
from uuid import UUID, uuid4

from pydantic import TypeAdapter, ValidationError
from sqlalchemy.exc import SQLAlchemyError

from buildlens import __version__
from buildlens.application.jobs import (
    JobCancelledError,
    JobFailure,
    JobLeaseLostError,
    JobRegistry,
    WorkerStore,
)
from buildlens.application.pipeline import classify
from buildlens.domain.jobs import (
    JOB_CONTRACT,
    Claim,
    JobClass,
    JobPayload,
    JobResult,
    Settlement,
)
from buildlens.infrastructure.persistence.jobs import PublicationGuard

log = logging.getLogger("buildlens.jobs")
_PAYLOAD: TypeAdapter[JobPayload] = TypeAdapter(JobPayload)


@dataclass(frozen=True, slots=True)
class WorkerLimits:
    lease_seconds: float = 30
    heartbeat_seconds: float = 10
    poll_seconds: float = 1
    drain_seconds: float = 30
    structural_capacity: int = 2


@dataclass(slots=True)
class WorkerSummary:
    worker: UUID
    succeeded: int = 0
    failed: int = 0
    rescheduled: int = 0
    cancelled: int = 0
    lost: int = 0
    abandoned: int = 0


class Attempt:
    """The context of one claimed attempt."""

    def __init__(
        self,
        claim: Claim,
        store: WorkerStore,
        services: Callable[[PublicationGuard], Any],
        timeout: float,
    ) -> None:
        self.claim, self._store, self._services = claim, store, services
        self.guard = PublicationGuard(claim)
        self.deadline = time.monotonic() + timeout
        self.next_beat = 0.0
        self.settling = False
        self.released = False
        self.stopping = Event()

    @cached_property
    def services(self) -> Any:
        return self._services(self.guard)

    @cached_property
    def parents(self) -> Mapping[UUID, JobResult]:
        return dict(self._store.parents(self.claim))

    def progress(self, stage: str, step: str) -> None:
        self._store.progress(self.claim, stage, step)


@dataclass(slots=True)
class _Shared:
    lock: Lock = field(default_factory=Lock)
    attempts: dict[tuple[UUID, int], Attempt] = field(default_factory=dict)
    # Slots that are claiming or running, and how many claims succeeded, for ``--once``.
    engaged: int = 0
    claims: int = 0


class Worker:
    def __init__(
        self,
        store: WorkerStore,
        registry: JobRegistry,
        services: Callable[[PublicationGuard], Any],
        classes: frozenset[JobClass],
        limits: WorkerLimits,
    ) -> None:
        unknown = classes - registry.classes
        if unknown or not classes:
            raise ValueError(f"No job handler uses these classes: {sorted(unknown) or 'none'}")
        self.id = uuid4()
        self._store, self._registry, self._services = store, registry, services
        self._classes, self._limits = classes, limits
        self._shared = _Shared()
        self._summary = WorkerSummary(self.id)

    # ------------------------------------------------------------------ lifecycle

    def run(self, stop: Event, *, once: bool = False) -> WorkerSummary:
        """Work until ``stop`` is set, or with ``once`` until nothing can be claimed now.

        After ``stop``, running jobs get the drain period. Whatever is still running then is
        abandoned: its heartbeat ends with this process, so another worker takes it over once the
        lease expires, and the guard keeps the abandoned attempt from committing."""
        capacity = self._store.register(
            self.id, self._classes, __version__, self._limits.structural_capacity
        )
        log.info("worker %s started for %s", self.id, ", ".join(sorted(self._classes)))
        finished, closing = Event(), Event()
        supervisor = Thread(target=self._supervise, args=(stop, finished), daemon=True)
        slots = [
            Thread(target=self._slot, args=(name, closing), name=f"job-{name}-{n}", daemon=True)
            for name in sorted(self._classes)
            for n in range(capacity[name])
        ]
        supervisor.start()
        for thread in slots:
            thread.start()
        while not stop.wait(min(0.2, self._limits.poll_seconds)):
            if once and self._drained():
                break
        closing.set()
        deadline = time.monotonic() + self._limits.drain_seconds
        while any(t.is_alive() for t in slots) and time.monotonic() < deadline:
            time.sleep(0.05)
        with self._shared.lock:
            for attempt in self._shared.attempts.values():
                attempt.released = True
                attempt.stopping.set()
                self._summary.abandoned += 1
        finished.set()
        supervisor.join(self._limits.heartbeat_seconds + 5)
        try:
            self._store.seen(self.id, draining=True, stopped=True)
        except SQLAlchemyError as error:
            log.warning("could not record worker stop (%s)", type(error).__name__)
        log.info("worker %s stopped, %d abandoned", self.id, self._summary.abandoned)
        return self._summary

    def _supervise(self, stop: Event, finished: Event) -> None:
        next_seen = next_reap = 0.0
        beat = self._limits.heartbeat_seconds
        while not finished.wait(min(0.5, beat / 4)):
            now = time.monotonic()
            with self._shared.lock:
                due = [a for a in self._shared.attempts.values() if not a.released]
            for attempt in due:
                self._keep(attempt, now)
            try:
                if now >= next_seen:
                    self._store.seen(self.id, draining=stop.is_set())
                    next_seen = now + beat
                if now >= next_reap:
                    self._store.reap()
                    next_reap = now + beat
            except SQLAlchemyError as error:
                log.warning("queue maintenance failed (%s); retrying", type(error).__name__)
                next_seen = max(next_seen, now + 1)
                next_reap = max(next_reap, now + 1)

    def _keep(self, attempt: Attempt, now: float) -> None:
        try:
            if now >= attempt.deadline and self._release(attempt):
                self._store.settle(attempt.claim, Settlement(kind="retry", code="JOB_TIMEOUT"))
                self._count("rescheduled")
                log.warning("job %s exceeded its time limit", attempt.claim.id)
            elif now >= attempt.next_beat:
                seen = self._store.heartbeat(attempt.claim, self._limits.lease_seconds)
                if seen == "cancel_requested":
                    attempt.stopping.set()
                if seen == "lost" and self._release(attempt):
                    self._count("lost")
                    log.warning("job %s lost its lease", attempt.claim.id)
                attempt.next_beat = now + self._limits.heartbeat_seconds
        except JobLeaseLostError:
            self._count("lost")
        except SQLAlchemyError as error:
            log.warning("heartbeat failed (%s); retrying", type(error).__name__)

    def _release(self, attempt: Attempt, *, settled: bool = False) -> bool:
        """Give up ownership exactly once, whoever notices first.

        A slot that is recording its outcome keeps ownership until it passes ``settled``. A
        recorded job has no lease, so its last heartbeat would otherwise report it as lost."""
        with self._shared.lock:
            if attempt.released or (attempt.settling and not settled):
                return False
            attempt.released = True
            attempt.stopping.set()
            return True

    def _count(self, name: str) -> None:
        with self._shared.lock:
            setattr(self._summary, name, getattr(self._summary, name) + 1)

    # ------------------------------------------------------------------ one slot

    def _slot(self, job_class: JobClass, closing: Event) -> None:
        while not closing.is_set():
            pause = self._limits.poll_seconds
            self._engage(1)
            try:
                claim = self._store.claim(self.id, job_class, self._limits.lease_seconds)
                if claim is not None:
                    self._attempt(claim)
                    continue
            except SQLAlchemyError as error:
                log.warning("claim failed (%s); retrying", type(error).__name__)
                pause = max(1.0, pause)
            finally:
                self._engage(-1)
            closing.wait(pause)

    def _engage(self, change: int) -> None:
        with self._shared.lock:
            self._shared.engaged += change

    def _drained(self) -> bool:
        """No slot is busy and nothing can be claimed. The claim count proves that no slot found
        work between the two looks, which could have released dependent jobs."""
        with self._shared.lock:
            if self._shared.engaged:
                return False
            claims = self._shared.claims
        try:
            if self._store.runnable(self._classes):
                return False
        except SQLAlchemyError:
            return False
        with self._shared.lock:
            return not self._shared.engaged and self._shared.claims == claims

    def _attempt(self, claim: Claim) -> None:
        log.info("job %s %s attempt %d", claim.id, claim.kind, claim.attempt)
        attempt = Attempt(claim, self._store, self._services, float("inf"))
        attempt.next_beat = time.monotonic() + self._limits.heartbeat_seconds
        with self._shared.lock:
            self._shared.attempts[claim.id, claim.fence] = attempt
            self._shared.claims += 1
        try:
            self._settle(attempt, self._execute(attempt))
        finally:
            with self._shared.lock:
                self._shared.attempts.pop((claim.id, claim.fence), None)

    def _execute(self, attempt: Attempt) -> Settlement:
        claim = attempt.claim
        try:
            handler = self._registry.handler(claim.kind)
            attempt.deadline = time.monotonic() + handler.timeout
            if claim.contract != JOB_CONTRACT:
                raise JobFailure("JOB_CONTRACT_UNSUPPORTED")
            payload = _PAYLOAD.validate_python(claim.payload)
            result = handler.execute(claim.project_id, payload, attempt)
            return Settlement(kind="succeeded", result=result)
        except ValidationError:
            return Settlement(kind="dead", code="JOB_PAYLOAD_INVALID")
        except JobCancelledError:
            return Settlement(kind="cancelled")
        except Exception as error:
            if attempt.guard.refused == "cancel_requested":
                return Settlement(kind="cancelled")
            verdict = classify(error)
            if verdict is None and isinstance(error, SQLAlchemyError):
                verdict = JobFailure("DATABASE_UNAVAILABLE", "retry")
            if verdict is None:
                # Type and place only: messages can quote repository content.
                log.error("job %s failed with %s", claim.id, _where(error))
                verdict = JobFailure("JOB_INTERNAL_ERROR")
            return Settlement(kind=verdict.disposition, code=verdict.code)

    def _settle(self, attempt: Attempt, outcome: Settlement) -> None:
        """Record the outcome, retrying a failing database for as long as the lease could last."""
        give_up = time.monotonic() + self._limits.lease_seconds
        with self._shared.lock:
            attempt.settling = True
        while not attempt.released:
            try:
                self._store.settle(attempt.claim, outcome)
            except JobLeaseLostError:
                if self._release(attempt, settled=True):
                    self._count("lost")
                    log.warning("job %s lost its lease", attempt.claim.id)
                return
            except SQLAlchemyError as error:
                if time.monotonic() >= give_up:
                    log.warning("job %s could not be settled", attempt.claim.id)
                    return
                log.warning("settle failed (%s); retrying", type(error).__name__)
                time.sleep(0.5)
                continue
            self._release(attempt, settled=True)
            self._count(
                {
                    "succeeded": "succeeded",
                    "dead": "failed",
                    "cancelled": "cancelled",
                }.get(outcome.kind, "rescheduled")
            )
            log.info("job %s %s %s", attempt.claim.id, outcome.kind, outcome.code or "")
            return


def _where(error: BaseException) -> str:
    trace = error.__traceback__
    place = "unknown"
    while trace is not None:
        code = trace.tb_frame.f_code
        place = f"{code.co_filename.rsplit('/', 1)[-1]}:{trace.tb_lineno}"
        trace = trace.tb_next
    return f"{type(error).__name__} at {place}"
