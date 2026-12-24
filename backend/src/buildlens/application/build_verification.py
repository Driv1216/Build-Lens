"""Independent verification admission and bounded native check execution.

Batch interface, frozen for background jobs (contract ``build-verification.v2``)::

    begin_batch(project, run, session, generation, request, *,
                deadline_seconds=None, publish=None) -> VerificationSession
    record_shard(project, run, session, batch, check, execution, scope_digest,
                 work) -> ExecutionReceipt
    combine(project, run, session, batch, expected_generation,
            request) -> VerificationSession

``begin_batch`` needs an operator-approved session at its current generation. It admits every
unattempted check, reserves the summed cost once, and moves the session to ``running`` with
``pending_batch`` in one transaction. ``publish(database_session, state)`` runs inside that
transaction, so job rows commit with the batch or not at all. The batch id is the request id,
and ``state.pending_batch.shards`` lists each ``check``, ``execution`` and declared ``seconds``.
Repeating the request returns the current session and does not call ``publish`` again.

``record_shard`` runs one check under its pinned execution id. It changes no Build or session
state, so shards may run in any order and in separate processes. A retained or reopened
completion is returned without executing again. An execution that started but did not finish
cannot restart: the runner refuses it, and the shard stays missing. ``scope_digest`` is
``state.scope_digest``. Raise ``*_BUSY`` and ``VERIFICATION_PHYSICAL_WORK_PENDING`` (outcome
``busy``) are safe to retry; every other error is final for that shard.

``combine`` runs after the shards settle, including when some failed. It fences each execution
that has no receipt, charges measured time, and publishes the report. A missing receipt is
``unresolved``, never a pass. ``expected_generation`` is the generation ``begin_batch`` returned.
Operator recovery of an abandoned batch is ``recover``, which performs the same settlement.
"""

from collections.abc import Callable
from math import ceil
from time import monotonic
from typing import Any, NamedTuple, Protocol
from uuid import UUID, uuid5

from buildlens.application.build_obligations import change_requirements, compile_obligations
from buildlens.application.builds import BuildService
from buildlens.application.tools import ToolError, Work
from buildlens.application.tracing import traced
from buildlens.domain.build_run import BuildRun
from buildlens.domain.build_verification import (
    CheckSpec,
    ExecutionReceipt,
    PolicyItem,
    VerificationObligation,
    VerificationReport,
    VerificationScope,
    VerificationTerms,
    assess,
    specification_digest,
)
from buildlens.domain.build_verification_session import (
    BatchReservation,
    BatchShard,
    PendingBatch,
    VerificationSession,
)
from buildlens.domain.repository_policy import RepositoryPolicy
from buildlens.domain.source import digest

Publish = Callable[[Any, VerificationSession], None]


class RetainedReceipt(NamedTuple):
    receipt: ExecutionReceipt
    elapsed_ms: int | None


class VerificationStore(Protocol):
    def create(self, state: VerificationSession) -> VerificationSession: ...
    def get(self, project: UUID, run: UUID, session: UUID) -> VerificationSession: ...
    def compare_swap(
        self,
        before: VerificationSession,
        after: VerificationSession,
        request: UUID,
        command: str,
    ) -> VerificationSession: ...
    def replay(
        self,
        project: UUID,
        run: UUID,
        request: UUID,
        command: str,
    ) -> VerificationSession | None: ...
    def record_return(
        self,
        state: VerificationSession,
        receipt: ExecutionReceipt,
        elapsed_ms: int | None = None,
    ) -> None: ...
    def pending_operation(
        self, project: UUID, run: UUID, request: UUID, command: str
    ) -> VerificationSession | None: ...
    def swap_with_build(
        self,
        before: VerificationSession,
        after: VerificationSession,
        build_before: BuildRun,
        build_after: BuildRun,
        request: UUID,
        action: str,
        command: str,
        publish: Publish | None = None,
    ) -> VerificationSession:
        """Publish both states, and anything ``publish`` writes, in one transaction."""
        ...

    def receipts(self, project: UUID, run: UUID, session: UUID) -> tuple[RetainedReceipt, ...]: ...


class VerificationRunner(Protocol):
    def admit(self, scope: VerificationScope, check: CheckSpec) -> bool: ...
    def execute(
        self,
        scope: VerificationScope,
        check: CheckSpec,
        execution: UUID,
        work: Work,
    ) -> ExecutionReceipt: ...
    def fence(self, scope: VerificationScope, execution: UUID) -> bool:
        """Durably forbid this execution's late start and confirm all physical work stopped.

        This must serialize with execute's start admission. A process-list snapshot
        is insufficient: recovery may race a worker that has not started its VM.
        Repeated fencing must preserve the terminal tombstone across host restarts.
        """
        ...


class VerificationEngine:
    def __init__(
        self,
        builds: BuildService,
        store: VerificationStore,
        runner: VerificationRunner,
        authenticate: Callable[[ExecutionReceipt], bool],
        impact_closed: Callable[[BuildRun], bool],
    ) -> None:
        self.builds, self.store, self.runner = builds, store, runner
        self.authenticate, self.impact_closed = authenticate, impact_closed

    @traced("build_verification.prepare")
    def prepare(
        self,
        project: UUID,
        run: UUID,
        session: UUID,
        environment: str,
        checks: tuple[CheckSpec, ...],
        impact_review: str | None = None,
        *,
        expected_generation: int | None = None,
        expected_checkpoint: str | None = None,
        policy: RepositoryPolicy | None = None,
    ) -> VerificationSession:
        """Pin the exact checks, required evidence and owner policy an approval will cover."""
        revision_checks, session_policy = checks, policy

        def specify(
            build: BuildRun, compiled: tuple[VerificationObligation, ...]
        ) -> tuple[
            tuple[VerificationObligation, ...], tuple[CheckSpec, ...], VerificationTerms | None
        ]:
            revision = self.builds.store.approved_revision(build.grant)
            policy_obligations = session_policy.obligations() if session_policy else ()
            compile_check = getattr(self.runner, "policy_check", None)
            policy_checks, items = [], []
            for item, obligation in zip(
                session_policy.checks if session_policy else (), policy_obligations, strict=True
            ):
                check = compile_check(item, obligation, environment) if compile_check else None
                if check is not None:
                    policy_checks.append(check)
                items.append(
                    PolicyItem(
                        obligation=obligation.id,
                        kind=item.kind,
                        mandatory=item.mandatory,
                        check=check.fingerprint if check else None,
                    )
                )
            return (
                (*compiled, *policy_obligations),
                (*revision_checks, *policy_checks),
                VerificationTerms(
                    changes=change_requirements(revision, compiled),
                    policy=session_policy.fingerprint if session_policy else None,
                    policy_items=tuple(items),
                ),
            )

        return self._prepare(
            project,
            run,
            session,
            environment,
            specify,
            impact_review,
            expected_generation,
            expected_checkpoint,
            policy,
        )

    def _prepare(
        self,
        project: UUID,
        run: UUID,
        session: UUID,
        environment: str,
        specify: Callable[
            [BuildRun, tuple[VerificationObligation, ...]],
            tuple[
                tuple[VerificationObligation, ...],
                tuple[CheckSpec, ...],
                VerificationTerms | None,
            ],
        ],
        impact_review: str | None,
        expected_generation: int | None,
        expected_checkpoint: str | None,
        policy: RepositoryPolicy | None,
    ) -> VerificationSession:
        state = self.builds.store.get(project, run)
        if (expected_generation is not None and state.generation != expected_generation) or (
            expected_checkpoint is not None and state.checkpoint != expected_checkpoint
        ):
            raise ToolError("VERIFICATION_PREPARATION_CHANGED", "conflict")
        if state.status != "ready_for_verification":
            raise ToolError("BUILD_IMPLEMENTATION_INCOMPLETE", "conflict")
        revision = self.builds.store.approved_revision(state.grant)
        obligations, checks, terms = specify(
            state, compile_obligations(revision, state.grant.strategy)
        )
        from buildlens.application.visual_coverage import enforce

        enforce(revision.visual, checks)
        scope = VerificationScope(
            project=project,
            run=run,
            checkpoint=state.checkpoint,
            input_manifest=state.checkpoint,
            environment=environment,
            specification=specification_digest(obligations, checks, terms),
            material_impact_resolved=self.impact_closed(state),
            material_impact_review=impact_review,
        )
        # This validates membership, exact obligation properties, and duplicate checks.
        assess(scope, obligations, checks, (), self.authenticate, terms)
        if any(not self.runner.admit(scope, check) for check in checks):
            raise ToolError("VERIFICATION_RECIPE_UNAVAILABLE", "denied")
        if revision.visual:
            preflight = getattr(self.runner, "preflight", None)
            if not preflight:
                raise ToolError("VISUAL_RUNNER_REQUIRED", "denied")
            preflight(state, checks)
        return self.store.create(
            VerificationSession(
                id=session,
                project=project,
                run=run,
                build_generation=state.generation,
                scope=scope,
                obligations=obligations,
                checks=checks,
                terms=terms,
                policy=policy,
            )
        )

    def report(self, state: VerificationSession) -> VerificationReport:
        """Reduce the retained receipts again under the rules this session was approved with."""
        return assess(
            state.scope,
            state.obligations,
            state.checks,
            state.receipts,
            self.authenticate,
            state.terms,
        )

    def _excerpts(self, state: VerificationSession) -> list[dict[str, object]]:
        """Screened failure text from the runner's private captures, at most 16 KiB in all."""
        read = getattr(self.runner, "failure_excerpt", None)
        if read is None:
            return []
        checks = {item.fingerprint: item for item in state.checks}
        found: list[dict[str, object]] = []
        size = 0
        for receipt in state.receipts:
            check = checks.get(receipt.check)
            if check is None or receipt.outcome != "violated" or not self.authenticate(receipt):
                continue
            excerpt = read(check, receipt)
            if excerpt is None:
                continue
            size += len(str(excerpt).encode())
            if size > 16384:
                break
            found.append(excerpt)
        return found

    def repair_failure(self, project: UUID, run: UUID, session: UUID) -> dict[str, object]:
        """Reauthenticate the native report before it can justify any repair."""
        state = self.store.get(project, run, session)
        self._state(project, run, session, state.generation)
        report = self.report(state)
        if (
            state.status != "complete"
            or state.report != report
            or not any(item.outcome == "violated" for item in report.obligations)
        ):
            raise ToolError("BUILD_REPAIR_REQUIRES_OBSERVED_FAILURE", "denied")
        excerpts = self._excerpts(state)
        return {
            "verification": str(state.id),
            "report": digest(report.model_dump(mode="json")),
            **({"excerpts": excerpts} if excerpts else {}),
            "failures": [
                item.model_dump(mode="json")
                for item in report.obligations
                if item.outcome == "violated"
            ],
            "checks": [item.fingerprint for item in state.checks],
        }

    def prepare_repaired(
        self,
        project: UUID,
        run: UUID,
        session: UUID,
        frozen: UUID,
        checkpoint: str,
        generation: int,
        review: str,
        work: Work,
    ) -> VerificationSession:
        """Bind the original CheckSpecs to a new exact candidate and new owner impact review."""
        state = self.builds.store.get(project, run)
        original = self.store.get(project, run, frozen)
        self.builds.store.approved_revision(state.grant)
        if (
            state.checkpoint != checkpoint
            or state.generation != generation
            or state.status != "ready_for_verification"
            or len(review.strip()) < 20
        ):
            raise ToolError("VERIFICATION_REPAIR_REBIND_CHANGED", "conflict")
        # No candidate input supplies fixture state, properties, expectations or comparisons.
        baseline = self.builds.checkpoints(run).index(state.grant.baseline, work)
        candidate = self.builds.checkpoints(run).index(checkpoint, work)
        changed = [
            p
            for p in sorted(set(baseline.files) | set(candidate.files))
            if baseline.files.get(p) != candidate.files.get(p)
        ]
        if original.scope.environment == "" or not original.checks:
            raise ToolError("VERIFICATION_FROZEN_SPEC_REQUIRED", "denied")
        owner_review = digest(["repair-impact-review.v1", checkpoint, changed, review])
        reviewed = VerificationEngine(
            self.builds,
            self.store,
            self.runner,
            self.authenticate,
            lambda current: current.checkpoint == checkpoint,
        )

        def frozen_specification(
            build: BuildRun, compiled: tuple[VerificationObligation, ...]
        ) -> tuple[
            tuple[VerificationObligation, ...], tuple[CheckSpec, ...], VerificationTerms | None
        ]:
            policy = original.policy.obligations() if original.policy else ()
            if (*compiled, *policy) != original.obligations:
                raise ToolError("VERIFICATION_FROZEN_SPEC_CHANGED", "conflict")
            return original.obligations, original.checks, original.terms

        return reviewed._prepare(
            project,
            run,
            session,
            original.scope.environment,
            frozen_specification,
            owner_review,
            generation,
            checkpoint,
            original.policy,
        )

    @traced("build_verification.approve")
    def approve(
        self,
        project: UUID,
        run: UUID,
        session: UUID,
        generation: int,
        request: UUID,
        confirmation: str,
    ) -> VerificationSession:
        command = digest(["verification_approve", str(session), generation, confirmation])
        replay = self.store.replay(project, run, request, command)
        if replay is not None:
            return replay
        state = self._state(project, run, session, generation)
        if state.status != "approval_required" or state.approval_digest != confirmation:
            raise ToolError("VERIFICATION_APPROVAL_CHANGED", "conflict")
        return self.store.compare_swap(state, state.changed(status="approved"), request, command)

    @traced("build_verification.advance")
    def advance(
        self,
        project: UUID,
        run: UUID,
        session: UUID,
        generation: int,
        request: UUID,
        work: Work,
    ) -> VerificationSession:
        command = digest(["verification_advance", str(session), generation])
        replay = self.store.replay(project, run, request, command)
        if replay is not None:
            return replay
        state = self._state(project, run, session, generation)
        if state.status != "approved":
            raise ToolError("VERIFICATION_NOT_READY", "conflict")
        attempted = {receipt.check for receipt in state.receipts}
        check = next((item for item in state.checks if item.fingerprint not in attempted), None)
        if check is None:
            return self.store.compare_swap(
                state,
                state.changed(status="complete", report=self.report(state)),
                request,
                command,
            )
        if not self.runner.admit(state.scope, check):
            raise ToolError("VERIFICATION_RECIPE_UNAVAILABLE", "denied")
        build = self.builds.store.get(project, run)
        jobs, output = self._cost(check)
        allowance = self._allowance(build, check, work)
        # Refusal happens before the first transition, so nothing needs recovery.
        self.builds.verification_reservation(build, allowance, jobs, output)
        reserved = state.changed(
            status="running", pending_check=check.fingerprint, pending_execution=request
        )
        self.store.compare_swap(state, reserved, request, command)
        charged = self.builds.reserve_verification(
            project,
            run,
            state.build_generation,
            request,
            allowance,
            jobs,
            output,
        )
        admitted = reserved.changed(build_generation=charged.generation)
        self.store.compare_swap(reserved, admitted, request, command)
        # A crash or uncertain execution remains running. It requires explicit
        # recovery, and never silently earns a result or re-executes the check.
        started = monotonic()
        receipt = self.runner.execute(state.scope, check, request, work.child(allowance))
        self._accept(state, check, receipt, "VERIFICATION_RECEIPT_INTEGRITY_FAILED")
        self.store.record_return(admitted, receipt)
        settled = self.builds.settle_verification(
            charged, request, allowance, min(allowance, ceil(monotonic() - started))
        )
        accepted = admitted.changed(
            status="approved",
            pending_check=None,
            pending_execution=None,
            receipts=(*state.receipts, receipt),
            build_generation=settled.generation,
        )
        return self.store.compare_swap(admitted, accepted, request, command)

    def _cost(self, check: CheckSpec) -> tuple[int, int]:
        jobs, output = getattr(self.runner, "cost", lambda _: (1, 0))(check)
        return int(jobs), int(output)

    def _seconds(self, check: CheckSpec) -> int:
        """Declared upper bound for one check, or zero when the runner declares none."""
        return int(getattr(self.runner, "deadline", lambda _: 0)(check))

    def _allowance(self, build: BuildRun, check: CheckSpec, work: Work) -> int:
        declared = self._seconds(check)
        remaining = build.grant.budget.work.active_seconds - build.used.get("active_seconds", 0)
        if remaining < max(1, declared):
            raise ToolError("BUILD_VERIFICATION_BUDGET_EXHAUSTED", "denied")
        if work.remaining() < declared:
            raise ToolError(
                "VISUAL_DEADLINE_INSUFFICIENT"
                if check.parameters.get("visual")
                else "VERIFICATION_DEADLINE_INSUFFICIENT",
                "denied",
            )
        return min(ceil(work.remaining()), remaining)

    def admissible(self, project: UUID, run: UUID, session: UUID, seconds: float) -> None:
        """Refuse a synchronous advance that could not finish. Changes nothing."""
        state = self.store.get(project, run, session)
        attempted = {receipt.check for receipt in state.receipts}
        check = next((item for item in state.checks if item.fingerprint not in attempted), None)
        if state.status == "approved" and check is not None:
            build = self.builds.store.get(project, run)
            allowance = self._allowance(build, check, Work(monotonic() + seconds))
            self.builds.verification_reservation(build, allowance, *self._cost(check))

    def _accept(
        self, state: VerificationSession, check: CheckSpec, receipt: ExecutionReceipt, code: str
    ) -> None:
        if (
            receipt.scope != state.scope
            or receipt.check != check.fingerprint
            or receipt.evidence_kind != check.evidence_kind
            or not self.authenticate(receipt)
        ):
            raise ToolError(code, "integrity_failed")

    @traced("build_verification.begin_batch")
    def begin_batch(
        self,
        project: UUID,
        run: UUID,
        session: UUID,
        generation: int,
        request: UUID,
        *,
        deadline_seconds: int | None = None,
        publish: Publish | None = None,
    ) -> VerificationSession:
        command = digest(["verification_batch", str(session), generation])
        if self.store.pending_operation(project, run, request, command) is not None:
            return self.store.get(project, run, session)
        state = self._state(project, run, session, generation)
        if state.status != "approved":
            raise ToolError("VERIFICATION_NOT_READY", "conflict")
        attempted = {receipt.check for receipt in state.receipts}
        pending = tuple(item for item in state.checks if item.fingerprint not in attempted)
        if not pending:
            raise ToolError("VERIFICATION_BATCH_EMPTY", "conflict")
        if any(not self.runner.admit(state.scope, check) for check in pending):
            raise ToolError("VERIFICATION_RECIPE_UNAVAILABLE", "denied")
        shards = tuple(
            BatchShard(
                check=check.fingerprint,
                execution=uuid5(request, check.fingerprint),
                seconds=max(1, self._seconds(check)),
            )
            for check in pending
        )
        if deadline_seconds is not None and any(
            shard.seconds > deadline_seconds for shard in shards
        ):
            raise ToolError("VERIFICATION_DEADLINE_INSUFFICIENT", "denied")
        costs = [self._cost(check) for check in pending]
        reservation = BatchReservation(
            active_seconds=sum(shard.seconds for shard in shards),
            jobs=sum(jobs for jobs, _ in costs),
            output_bytes=sum(output for _, output in costs),
        )
        build = self.builds.store.get(project, run)
        charged = self.builds.verification_reservation(
            build, reservation.active_seconds, reservation.jobs, reservation.output_bytes
        )
        return self.store.swap_with_build(
            state,
            state.changed(
                status="running",
                pending_batch=PendingBatch(id=request, shards=shards, reservation=reservation),
                build_generation=charged.generation,
            ),
            build,
            charged,
            request,
            "verification_reserved",
            command,
            publish,
        )

    @traced("build_verification.record_shard")
    def record_shard(
        self,
        project: UUID,
        run: UUID,
        session: UUID,
        batch: UUID,
        check: str,
        execution: UUID,
        scope_digest: str,
        work: Work,
    ) -> ExecutionReceipt:
        state = self.store.get(project, run, session)
        pending = state.pending_batch
        shard = next((i for i in pending.shards if i.check == check), None) if pending else None
        spec = next((item for item in state.checks if item.fingerprint == check), None)
        if (
            state.status != "running"
            or pending is None
            or pending.id != batch
            or shard is None
            or spec is None
            or shard.execution != execution
            or state.scope_digest != scope_digest
        ):
            raise ToolError("VERIFICATION_BATCH_CHANGED", "conflict")
        retained = self._retained(state).get(check)
        if retained is not None:
            return retained.receipt
        self._state(project, run, session, state.generation)
        receipt = self._reopen(state, spec, execution)
        elapsed = None
        if receipt is None:
            if work.remaining() < shard.seconds:
                raise ToolError("VERIFICATION_DEADLINE_INSUFFICIENT", "denied")
            if not self.runner.admit(state.scope, spec):
                raise ToolError("VERIFICATION_RECIPE_UNAVAILABLE", "denied")
            started = monotonic()
            receipt = self.runner.execute(state.scope, spec, execution, work.child(shard.seconds))
            elapsed = int((monotonic() - started) * 1000)
            self._accept(state, spec, receipt, "VERIFICATION_RECEIPT_INTEGRITY_FAILED")
        self.store.record_return(state, receipt, elapsed)
        return receipt

    @traced("build_verification.combine")
    def combine(
        self,
        project: UUID,
        run: UUID,
        session: UUID,
        batch: UUID,
        expected_generation: int,
        request: UUID,
    ) -> VerificationSession:
        command = digest(["verification_combine", str(session), str(batch), expected_generation])
        replay = self.store.replay(project, run, request, command)
        if replay is not None:
            return replay
        state = self.store.get(project, run, session)
        if (
            state.generation != expected_generation
            or state.status != "running"
            or state.pending_batch is None
            or state.pending_batch.id != batch
        ):
            raise ToolError("VERIFICATION_BATCH_CHANGED", "conflict")
        return self._settle_batch(state, request, command)

    def _retained(self, state: VerificationSession) -> dict[str, RetainedReceipt]:
        """Receipts this session's shards returned, authenticated again on every read."""
        checks = {item.fingerprint: item for item in state.checks}
        found: dict[str, RetainedReceipt] = {}
        for item in self.store.receipts(state.project, state.run, state.id):
            check = checks.get(item.receipt.check)
            if check is not None and item.receipt.scope == state.scope:
                self._accept(state, check, item.receipt, "VERIFICATION_RECEIPT_INTEGRITY_FAILED")
                found.setdefault(item.receipt.check, item)
        return found

    def _reopen(
        self, state: VerificationSession, check: CheckSpec, execution: UUID
    ) -> ExecutionReceipt | None:
        """Read back a protected completion. Never starts work."""
        reconcile = getattr(self.runner, "reconcile", None)
        receipt: ExecutionReceipt | None = (
            reconcile(state.scope, check, execution) if reconcile else None
        )
        if receipt is not None:
            self._accept(state, check, receipt, "VERIFICATION_RECOVERY_RECEIPT_INVALID")
        return receipt

    def _settle_batch(
        self, state: VerificationSession, request: UUID, command: str
    ) -> VerificationSession:
        batch = state.pending_batch
        if batch is None:
            raise ToolError("VERIFICATION_BATCH_CHANGED", "conflict")
        retained = self._retained(state)
        checks = {item.fingerprint: item for item in state.checks}
        receipts, spent = [], 0
        for shard in batch.shards:
            found = retained.get(shard.check)
            if found is None:
                # A fenced execution can no longer start, so an absent receipt is final.
                if not self.runner.fence(state.scope, shard.execution):
                    raise ToolError("VERIFICATION_PHYSICAL_WORK_PENDING", "busy")
                receipt = self._reopen(state, checks[shard.check], shard.execution)
                if receipt is None:
                    never = getattr(self.runner, "proven_non_execution", lambda *_: False)
                    spent += 0 if never(state.scope, shard.execution) else shard.seconds
                    continue
                self.store.record_return(state, receipt)
                found = RetainedReceipt(receipt, None)
            receipts.append(found.receipt)
            spent += (
                shard.seconds
                if found.elapsed_ms is None
                else min(shard.seconds, ceil(found.elapsed_ms / 1000))
            )
        build = self.builds.store.get(state.project, state.run)
        if (
            build.generation != state.build_generation
            or build.status != "ready_for_verification"
            or build.checkpoint != state.scope.checkpoint
        ):
            raise ToolError("VERIFICATION_BUILD_CHANGED", "conflict")
        used = dict(build.used)
        used["active_seconds"] -= batch.reservation.active_seconds - spent
        settled = build.changed(used=used)
        combined = state.model_copy(update={"receipts": (*state.receipts, *receipts)})
        return self.store.swap_with_build(
            state,
            state.changed(
                status="complete",
                pending_batch=None,
                receipts=combined.receipts,
                report=self.report(combined),
                build_generation=settled.generation,
            ),
            build,
            settled,
            request,
            "verification_settled",
            command,
        )

    def settle_operation(
        self, project: UUID, run: UUID, session: UUID, request: UUID, command: str
    ) -> VerificationSession | None:
        """Bring one interrupted advance to a legal state, or return None if it never began.

        Recovery reuses the native path: the execution is fenced first, a completed receipt is
        reopened, and an unknown effect closes the session rather than running again.
        """
        try:
            replay = self.store.replay(project, run, request, command)
            if replay is not None:
                return self.store.get(project, run, session)
        except ToolError as error:
            if error.code != "VERIFICATION_PENDING_REQUIRES_RECOVERY":
                raise
        else:
            return None
        current = self.store.get(project, run, session)
        if current.status == "running" and current.pending_execution == request:
            return self.recover(
                project,
                run,
                session,
                current.generation,
                uuid5(request, "native-recovery"),
                current.fingerprint,
            )
        return current

    def reconcile_operation(
        self,
        project: UUID,
        run: UUID,
        session: UUID,
        request: UUID,
        command: str,
    ) -> VerificationSession | None:
        try:
            return self.store.replay(project, run, request, command)
        except ToolError as error:
            if error.code != "VERIFICATION_PENDING_REQUIRES_RECOVERY":
                raise
        pending_read = getattr(self.store, "pending_operation", None)
        pending = pending_read(project, run, request, command) if pending_read else None
        if pending is None or pending.pending_check is None or pending.pending_execution != request:
            return None
        latest = self.store.get(project, run, session)
        check = next((c for c in pending.checks if c.fingerprint == pending.pending_check), None)
        reconcile = getattr(self.runner, "reconcile", None)
        if check is None or latest.status not in {"approved", "complete"}:
            return None
        result = reconcile(pending.scope, check, request) if reconcile else None
        if result is not None and self.authenticate(result) and result in latest.receipts:
            return latest
        non_execution = getattr(self.runner, "proven_non_execution", lambda *_: False)(
            pending.scope, request
        )
        return latest if non_execution else None

    def _state(
        self,
        project: UUID,
        run: UUID,
        session: UUID,
        generation: int,
    ) -> VerificationSession:
        state = self.store.get(project, run, session)
        if state.generation != generation:
            raise ToolError("VERIFICATION_GENERATION_CHANGED", "conflict")
        build = self.builds.store.get(project, run)
        self.builds.store.approved_revision(build.grant)
        if (
            build.generation != state.build_generation
            or build.checkpoint != state.scope.checkpoint
            or build.status != "ready_for_verification"
        ):
            raise ToolError("VERIFICATION_BUILD_CHANGED", "conflict")
        return state

    @traced("build_verification.recover")
    def recover(
        self,
        project: UUID,
        run: UUID,
        session: UUID,
        generation: int,
        request: UUID,
        confirmation: str,
    ) -> VerificationSession:
        command = digest(["verification_recover", str(session), generation, confirmation])
        replay = self.store.replay(project, run, request, command)
        if replay is not None:
            return replay
        state = self.store.get(project, run, session)
        if (
            state.generation != generation
            or state.status != "running"
            or state.fingerprint != confirmation
        ):
            raise ToolError("VERIFICATION_RECOVERY_CHANGED", "conflict")
        if state.pending_batch is not None:
            return self._settle_batch(state, request, command)
        if state.pending_check is None or state.pending_execution is None:
            raise ToolError("VERIFICATION_RECOVERY_CHANGED", "conflict")
        if not self.runner.fence(state.scope, state.pending_execution):
            raise ToolError("VERIFICATION_PHYSICAL_WORK_PENDING", "busy")
        build = self.builds.store.get(project, run)

        if build.status != "ready_for_verification" or build.checkpoint != state.scope.checkpoint:
            raise ToolError("VERIFICATION_BUILD_CHANGED", "conflict")
        check = next(
            (item for item in state.checks if item.fingerprint == state.pending_check), None
        )
        if check is None:
            raise ToolError("VERIFICATION_PENDING_CHECK_UNKNOWN", "integrity_failed")
        receipt = self._reopen(state, check, state.pending_execution)
        receipts = state.receipts
        if receipt is not None:
            self.store.record_return(state, receipt)
            if receipt not in receipts:
                receipts = (*receipts, receipt)
        non_execution = getattr(self.runner, "proven_non_execution", lambda *_: False)(
            state.scope, state.pending_execution
        )
        # Physical teardown does not prove non-execution. Unknown effects close this attempt;
        # a fresh verification session and approval are required for any new attempt.
        recovered = state.changed(
            status="approved" if receipt is not None or non_execution else "cancelled",
            pending_check=None,
            pending_execution=None,
            receipts=receipts,
            build_generation=build.generation,
        )
        return self.store.compare_swap(state, recovered, request, command)
