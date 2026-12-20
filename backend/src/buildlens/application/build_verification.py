"""Independent verification admission and bounded native check execution."""

from collections.abc import Callable
from math import ceil
from time import monotonic
from typing import Protocol
from uuid import UUID

from buildlens.application.build_obligations import compile_obligations
from buildlens.application.builds import BuildService
from buildlens.application.tools import ToolError, Work
from buildlens.application.tracing import traced
from buildlens.domain.build_run import BuildRun
from buildlens.domain.build_verification import (
    CheckSpec,
    ExecutionReceipt,
    VerificationScope,
    assess,
    specification_digest,
)
from buildlens.domain.build_verification_session import VerificationSession
from buildlens.domain.source import digest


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
    def record_return(self, state: VerificationSession, receipt: ExecutionReceipt) -> None: ...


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
    ) -> VerificationSession:
        state = self.builds.store.get(project, run)
        if (expected_generation is not None and state.generation != expected_generation) or (
            expected_checkpoint is not None and state.checkpoint != expected_checkpoint
        ):
            raise ToolError("VERIFICATION_PREPARATION_CHANGED", "conflict")
        if state.status != "ready_for_verification":
            raise ToolError("BUILD_IMPLEMENTATION_INCOMPLETE", "conflict")
        revision = self.builds.store.approved_revision(state.grant)
        obligations = compile_obligations(revision, state.grant.strategy)
        from buildlens.application.visual_coverage import enforce

        enforce(revision.visual, checks)
        scope = VerificationScope(
            project=project,
            run=run,
            checkpoint=state.checkpoint,
            input_manifest=state.checkpoint,
            environment=environment,
            specification=specification_digest(obligations, checks),
            material_impact_resolved=self.impact_closed(state),
            material_impact_review=impact_review,
        )
        # This validates membership, exact obligation properties, and duplicate checks.
        assess(scope, obligations, checks, (), self.authenticate)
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
            )
        )

    def repair_failure(self, project: UUID, run: UUID, session: UUID) -> dict[str, object]:
        """Reauthenticate the native report before it can justify any repair."""
        state = self.store.get(project, run, session)
        self._state(project, run, session, state.generation)
        report = assess(
            state.scope, state.obligations, state.checks, state.receipts, self.authenticate
        )
        if (
            state.status != "complete"
            or state.report != report
            or not any(item.outcome == "violated" for item in report.obligations)
        ):
            raise ToolError("BUILD_REPAIR_REQUIRES_OBSERVED_FAILURE", "denied")
        return {
            "verification": str(state.id),
            "report": digest(report.model_dump(mode="json")),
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
        return reviewed.prepare(
            project,
            run,
            session,
            original.scope.environment,
            original.checks,
            owner_review,
            expected_generation=generation,
            expected_checkpoint=checkpoint,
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
            report = assess(
                state.scope, state.obligations, state.checks, state.receipts, self.authenticate
            )
            return self.store.compare_swap(
                state, state.changed(status="complete", report=report), request, command
            )
        if not self.runner.admit(state.scope, check):
            raise ToolError("VERIFICATION_RECIPE_UNAVAILABLE", "denied")
        if check.parameters.get("visual"):
            build = self.builds.store.get(project, run)
            remaining = build.grant.budget.work.active_seconds - build.used.get("active_seconds", 0)
            if min(work.remaining(), remaining) < getattr(
                self.runner, "deadline", lambda _: 100000
            )(check):
                raise ToolError("VISUAL_DEADLINE_INSUFFICIENT", "denied")
        reserved = state.changed(
            status="running", pending_check=check.fingerprint, pending_execution=request
        )
        self.store.compare_swap(state, reserved, request, command)
        build = self.builds.store.get(project, run)
        self.builds.store.approved_revision(build.grant)
        remaining = build.grant.budget.work.active_seconds - build.used.get("active_seconds", 0)
        allowance = min(ceil(work.remaining()), remaining)
        charged = self.builds.reserve_verification(
            project,
            run,
            state.build_generation,
            request,
            allowance,
            *getattr(self.runner, "cost", lambda _: (1, 0))(check),
        )
        admitted = reserved.changed(build_generation=charged.generation)
        self.store.compare_swap(reserved, admitted, request, command)
        # A crash or uncertain execution remains running. It requires explicit
        # recovery, and never silently earns a result or re-executes the check.
        started = monotonic()
        receipt = self.runner.execute(state.scope, check, request, work.child(allowance))
        if (
            receipt.scope != state.scope
            or receipt.check != check.fingerprint
            or receipt.evidence_kind != check.evidence_kind
            or not self.authenticate(receipt)
        ):
            raise ToolError("VERIFICATION_RECEIPT_INTEGRITY_FAILED", "integrity_failed")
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
            or state.pending_check is None
            or state.pending_execution is None
        ):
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
        reconcile = getattr(self.runner, "reconcile", None)
        receipt = reconcile(state.scope, check, state.pending_execution) if reconcile else None
        receipts = state.receipts
        if receipt is not None:
            if (
                receipt.scope != state.scope
                or receipt.check != check.fingerprint
                or receipt.evidence_kind != check.evidence_kind
                or not self.authenticate(receipt)
            ):
                raise ToolError("VERIFICATION_RECOVERY_RECEIPT_INVALID", "integrity_failed")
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
