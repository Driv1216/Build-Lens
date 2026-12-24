"""Native Build transitions. Candidate writes are private and publish through fenced CAS."""

from collections.abc import Callable
from math import ceil
from time import monotonic
from typing import Protocol, cast
from uuid import UUID

from pydantic import JsonValue

from buildlens.application.tools import ToolError, Work
from buildlens.application.tracing import traced
from buildlens.domain.build_budget import BudgetExtension, BuildBudget, authorize_extension
from buildlens.domain.build_run import Application, BuildGrant, BuildRun, NoChange, TaskProgress
from buildlens.domain.build_workspace import (
    AnyEditBatch,
    Checkpoint,
    CheckpointIndex,
    EditRejected,
    File,
    SymbolResolver,
    apply_batch,
)
from buildlens.domain.planning import Revision
from buildlens.domain.source import ContentRejectedError, digest


class Builds(Protocol):
    def approved_revision(self, grant: BuildGrant) -> Revision: ...
    def create(self, run: BuildRun) -> BuildRun: ...
    def get(self, project: UUID, run: UUID) -> BuildRun: ...
    def compare_swap(
        self, before: BuildRun, after: BuildRun, request: UUID, action: str, command: str
    ) -> BuildRun: ...
    def replay(self, project: UUID, run: UUID, request: UUID, command: str) -> BuildRun | None: ...
    def latest_request(self, state: BuildRun) -> UUID | None: ...


class Checkpoints(Protocol):
    def initialize(self, work: Work) -> None: ...
    def retain(self, checkpoint: Checkpoint, work: Work) -> str: ...
    def open(self, checkpoint: str, work: Work) -> Checkpoint: ...
    def collect(self, pins: frozenset[str], work: Work) -> dict[str, int]: ...
    def index(self, checkpoint: str, work: Work) -> CheckpointIndex: ...
    def read(self, checkpoint: str, path: str, work: Work) -> File: ...
    def page(self, checkpoint: str, after: str, limit: int, work: Work) -> dict[str, File]: ...


class BuildService:
    def __init__(self, store: Builds, checkpoints: Callable[[UUID], Checkpoints]) -> None:
        self.store = store
        self.checkpoints = checkpoints

    def prepare(self, grant: BuildGrant, baseline: Checkpoint, work: Work) -> BuildRun:
        revision = self.store.approved_revision(grant)
        if baseline.fingerprint != grant.baseline:
            raise ToolError("BUILD_BASELINE_MISMATCH", "conflict")
        strategy = next(
            (item for item in revision.draft.strategies if item.id == grant.strategy), None
        )
        if strategy is None or len({task.id for task in strategy.tasks}) != len(strategy.tasks):
            raise ToolError("BUILD_STRATEGY_INVALID", "invalid")
        tasks = tuple(
            TaskProgress(
                id=task.id,
                prerequisites=tuple(item.task for item in task.prerequisites),
            )
            for task in strategy.tasks
        )
        order = revision.order.get(grant.strategy, [])
        if (
            not tasks
            or set(order) != {task.id for task in tasks}
            or len(order) != len(tasks)
            or any(
                prerequisite not in order[: order.index(task.id)]
                for task in tasks
                for prerequisite in task.prerequisites
            )
        ):
            raise ToolError("BUILD_TASK_ORDER_INVALID", "invalid")
        checkpoints = self.checkpoints(grant.run)
        try:
            checkpoints.initialize(work)
        except FileExistsError:
            # Reusing an immutable input after an interrupted preparation is safe.
            pass
        checkpoints.retain(baseline, work)
        return self.store.create(
            BuildRun(
                grant=grant, checkpoint=grant.baseline, checkpoints=(grant.baseline,), tasks=tasks
            )
        )

    @traced("builds.approve")
    def approve(
        self,
        project: UUID,
        run: UUID,
        generation: int,
        request: UUID,
        confirmation: str,
        *,
        terminal: bool = True,
    ) -> BuildRun:
        """``terminal`` is false for a paired browser, which cannot lift default protection."""
        command = digest(["approve", generation, confirmation])
        replay = self.store.replay(project, run, request, command)
        if replay is not None:
            return replay
        state = self._state(project, run, generation)
        if state.status != "approval_required" or state.grant.fingerprint != confirmation:
            raise ToolError("BUILD_APPROVAL_PRECONDITION_FAILED", "conflict")
        if state.grant.scope.unprotected and not terminal:
            raise ToolError("BUILD_PROTECTED_PATHS_REQUIRE_TERMINAL", "denied")
        self.store.approved_revision(state.grant)
        return self.store.compare_swap(
            state, state.changed(status="ready"), request, "approved", command
        )

    def repair_confirmation(
        self, state: BuildRun, verification: str, failure: dict[str, object]
    ) -> str:
        return str(
            digest(
                [
                    "build-repair-reopen.v1",
                    state.grant.fingerprint,
                    state.generation,
                    state.checkpoint,
                    verification,
                    [item.model_dump(mode="json") for item in state.tasks],
                    failure,
                ]
            )
        )

    def reopen_for_repair(
        self,
        project: UUID,
        run: UUID,
        generation: int,
        request: UUID,
        verification: str,
        failure: dict[str, object],
        confirmation: str,
    ) -> BuildRun:
        """Reopen original tasks under an exact native verification failure approval."""
        from buildlens.domain.build_agent import AgentObservation, AgentState

        command = digest(["repair_reopen", generation, verification, failure, confirmation])
        replay = self.store.replay(project, run, request, command)
        if replay is not None:
            return replay
        state = self._state(project, run, generation)
        self.store.approved_revision(state.grant)
        if state.status != "ready_for_verification" or confirmation != self.repair_confirmation(
            state, verification, failure
        ):
            raise ToolError("BUILD_REPAIR_APPROVAL_CHANGED", "conflict")
        if (
            state.used.get("edit_batches", 0) >= state.grant.budget.work.edit_batches
            or state.used.get("model_admissions", 0) >= state.grant.budget.work.model_admissions
            or state.used.get("active_seconds", 0) >= state.grant.budget.work.active_seconds
        ):
            raise ToolError("BUILD_REPAIR_BUDGET_EXHAUSTED", "denied")
        observation = AgentObservation(
            checkpoint=state.checkpoint,
            kind="verification_failure",
            payload={
                "verification": verification,
                "failure_digest": digest(failure),
                "failures": cast(JsonValue, failure.get("failures", [])),
                "excerpts": cast(JsonValue, failure.get("excerpts", [])),
                "outbound_allowed": True,
            },
            outcome="verification failed",
        )
        agent = AgentState(observations=(observation,))
        tasks = tuple(
            TaskProgress(id=item.id, prerequisites=item.prerequisites) for item in state.tasks
        )
        return self.store.compare_swap(
            state,
            state.changed(
                status="ready", tasks=tasks, agent=agent, active_task=None, pending_request=None
            ),
            request,
            "repair_reopened",
            command,
        )

    @traced("builds.edit")
    def edit(
        self,
        project: UUID,
        run: UUID,
        generation: int,
        request: UUID,
        task: str,
        batch: AnyEditBatch,
        work: Work,
        resolve_symbol: SymbolResolver | None = None,
    ) -> BuildRun:
        command = digest(["edit", generation, task, batch.model_dump(mode="json")])
        replay = self.store.replay(project, run, request, command)
        if replay is not None:
            return replay
        state = self._state(project, run, generation)
        if state.status != "ready":
            raise ToolError("BUILD_NOT_READY", "conflict")
        revision = self.store.approved_revision(state.grant)
        if revision.visual and revision.visual.mode == "diagnostic":
            raise ToolError("DIAGNOSTIC_READ_ONLY", "denied")
        selected = next((item for item in state.tasks if item.id == task), None)
        completed = {item.id for item in state.tasks if item.status == "implemented"}
        if (
            selected is None
            or selected.status == "implemented"
            or not set(selected.prerequisites) <= completed
        ):
            raise ToolError("BUILD_TASK_NOT_READY", "conflict")
        used = dict(state.used)
        used["edit_batches"] = used.get("edit_batches", 0) + 1
        if used["edit_batches"] > state.grant.budget.work.edit_batches:
            raise ToolError("BUILD_EDIT_BUDGET_EXHAUSTED", "denied")
        remaining = state.grant.budget.work.active_seconds - used.get("active_seconds", 0)
        if remaining <= 0:
            raise ToolError("BUILD_ACTIVE_BUDGET_EXHAUSTED", "denied")
        allowance = min(remaining, ceil(work.remaining()))
        work = work.child(allowance)
        started = monotonic()
        prior_active = used.get("active_seconds", 0)
        used["active_seconds"] = prior_active + allowance
        reserved = state.changed(
            status="editing", pending_request=request, active_task=task, used=used
        )
        # The durable reservation prevents interruption from resetting consumed work.
        self.store.compare_swap(state, reserved, request, "edit_reserved", command)
        try:
            checkpoints = self.checkpoints(run)
            original = checkpoints.open(state.checkpoint, work)
            candidate = apply_batch(original, batch, state.grant.scope.edits(), resolve_symbol)
            if candidate.fingerprint == original.fingerprint:
                raise EditRejected("EDIT_NO_PROGRESS")
            checkpoints.retain(candidate, work)
        except (ValueError, ToolError, OSError, ContentRejectedError):
            settled = dict(reserved.used)
            settled["active_seconds"] = prior_active + min(allowance, ceil(monotonic() - started))
            failed = reserved.changed(
                status="ready", pending_request=None, active_task=None, used=settled
            )
            self.store.compare_swap(reserved, failed, request, "edit_failed", command)
            raise
        tasks = tuple(
            item.model_copy(update={"status": "implementing", "checkpoint": candidate.fingerprint})
            if item.id == task
            else item
            for item in reserved.tasks
        )
        settled = dict(reserved.used)
        settled["active_seconds"] = prior_active + min(allowance, ceil(monotonic() - started))
        updated = reserved.changed(
            status="ready",
            checkpoint=candidate.fingerprint,
            tasks=tasks,
            pending_request=None,
            active_task=None,
            used=settled,
            checkpoints=tuple(dict.fromkeys((*reserved.checkpoints, candidate.fingerprint))),
        )
        return self.store.compare_swap(reserved, updated, request, "edited", command)

    @traced("builds.complete_task")
    def complete_task(
        self,
        project: UUID,
        run: UUID,
        generation: int,
        request: UUID,
        task: str,
        no_change: NoChange | None = None,
    ) -> BuildRun:
        """Mark one task implemented. ``no_change`` records why it needed no edit instead."""
        command = digest(
            ["complete_task", generation, task]
            if no_change is None
            else ["complete_task", generation, task, no_change.model_dump(mode="json")]
        )
        replay = self.store.replay(project, run, request, command)
        if replay is not None:
            return replay
        state = self._state(project, run, generation)
        selected = next((item for item in state.tasks if item.id == task), None)
        expected = "implementing" if no_change is None else "pending"
        if state.status != "ready" or selected is None or selected.status != expected:
            raise ToolError("BUILD_TASK_NOT_IMPLEMENTED", "conflict")
        update: dict[str, object] = {"status": "implemented"}
        if no_change is not None:
            self._admit_no_change(state, selected, no_change)
            update |= {"no_change": no_change, "checkpoint": state.checkpoint}
        tasks = tuple(
            item.model_copy(update=update) if item.id == task else item for item in state.tasks
        )
        status = (
            "ready_for_verification"
            if all(item.status == "implemented" for item in tasks)
            else "ready"
        )
        return self.store.compare_swap(
            state, state.changed(tasks=tasks, status=status), request, "task_implemented", command
        )

    def _admit_no_change(self, state: BuildRun, task: TaskProgress, claim: NoChange) -> None:
        completed = {item.id for item in state.tasks if item.status == "implemented"}
        if not set(task.prerequisites) <= completed:
            raise ToolError("BUILD_TASK_NOT_READY", "conflict")
        index = self.checkpoints(state.grant.run).index(state.checkpoint, Work(monotonic() + 10))
        known = set(index.files)
        if state.agent is not None:
            known |= {item.fingerprint for item in state.agent.observations}
        if not set(claim.evidence) <= known:
            raise ToolError("BUILD_NO_CHANGE_EVIDENCE_UNKNOWN", "invalid")

    def mark_applied(
        self, project: UUID, run: UUID, request: UUID, application: Application
    ) -> BuildRun:
        """End the run after its checkout change settled. Safe to repeat."""
        state = self.store.get(project, run)
        if state.status == "applied" and state.application == application:
            return state
        if state.status != "ready_for_verification" or state.checkpoint != application.checkpoint:
            raise ToolError("BUILD_APPLICATION_STATE_CHANGED", "conflict")
        return self.store.compare_swap(
            state,
            state.changed(status="applied", application=application),
            request,
            "applied",
            digest(["applied", application.model_dump(mode="json")]),
        )

    def cancel(self, project: UUID, run: UUID, generation: int, request: UUID) -> BuildRun:
        command = digest(["cancel", generation])
        replay = self.store.replay(project, run, request, command)
        if replay is not None:
            return replay
        state = self._state(project, run, generation)
        if state.status == "applied":
            raise ToolError("BUILD_ALREADY_APPLIED", "conflict")
        from buildlens.domain.runtime_exploration import ServiceJob

        if (
            state.execution is not None
            and isinstance(state.execution.job, ServiceJob)
            and state.execution.job.scenario.visual
            and not state.grant.scope.effects
        ):
            raise ToolError("DIAGNOSTIC_SETTLEMENT_REQUIRED", "conflict")
        return self.store.compare_swap(
            state,
            state.changed(status="cancelled", pending_request=None, active_task=None),
            request,
            "cancelled",
            command,
        )

    def extend_budget(
        self,
        project: UUID,
        run: UUID,
        generation: int,
        request: UUID,
        proposal: BudgetExtension,
        confirmation: str,
        ceiling: BuildBudget,
    ) -> BuildRun:
        command = digest(["extend_budget", generation, proposal.fingerprint, confirmation])
        replay = self.store.replay(project, run, request, command)
        if replay is not None:
            return replay
        state = self._state(project, run, generation)
        if state.status not in {"ready", "ready_for_verification"}:
            raise ToolError("BUILD_BUDGET_EXTENSION_NOT_READY", "conflict")
        try:
            budget = authorize_extension(
                proposal,
                run=run,
                current_grant=state.grant.fingerprint,
                generation=generation,
                current_budget=state.grant.budget,
                policy_ceiling=ceiling,
                approved_digest=confirmation,
            )
        except ValueError as error:
            raise ToolError(str(error), "denied") from None
        grant = state.grant.model_copy(update={"budget": budget})
        return self.store.compare_swap(
            state, state.changed(grant=grant), request, "budget_extended", command
        )

    def reserve_verification(
        self,
        project: UUID,
        run: UUID,
        generation: int,
        request: UUID,
        allowance: int,
        jobs: int = 1,
        output_bytes: int = 0,
    ) -> BuildRun:
        command = digest(["verification_reserved", generation, allowance, jobs, output_bytes])
        replay = self.store.replay(project, run, request, command)
        if replay is not None:
            return replay
        state = self._state(project, run, generation)
        if state.status != "ready_for_verification":
            raise ToolError("BUILD_IMPLEMENTATION_INCOMPLETE", "conflict")
        return self.store.compare_swap(
            state,
            self.verification_reservation(state, allowance, jobs, output_bytes),
            request,
            "verification_reserved",
            command,
        )

    @staticmethod
    def verification_reservation(
        state: BuildRun, allowance: int, jobs: int, output_bytes: int
    ) -> BuildRun:
        """The charged successor state, or a refusal. Publishing it is the caller's step."""
        used = dict(state.used)
        used["verification_jobs"] = used.get("verification_jobs", 0) + jobs
        used["output_bytes"] = used.get("output_bytes", 0) + output_bytes
        used["active_seconds"] = used.get("active_seconds", 0) + allowance
        if (
            allowance <= 0
            or jobs <= 0
            or output_bytes < 0
            or used["output_bytes"] > state.grant.budget.work.output_bytes
            or used["verification_jobs"] > state.grant.budget.work.verification_jobs
            or used["active_seconds"] > state.grant.budget.work.active_seconds
        ):
            raise ToolError("BUILD_VERIFICATION_BUDGET_EXHAUSTED", "denied")
        return state.changed(used=used)

    def settle_verification(
        self,
        reservation: BuildRun,
        request: UUID,
        allowance: int,
        actual: int,
    ) -> BuildRun:
        if not 0 <= actual <= allowance:
            raise ToolError("BUILD_VERIFICATION_SETTLEMENT_INVALID", "invalid")
        used = dict(reservation.used)
        used["active_seconds"] -= allowance - actual
        return self.store.compare_swap(
            reservation,
            reservation.changed(used=used),
            request,
            "verification_settled",
            digest(["verification_settled", reservation.generation, allowance, actual]),
        )

    @traced("builds.rollback")
    def rollback(
        self,
        project: UUID,
        run: UUID,
        generation: int,
        request: UUID,
        checkpoint: str,
        work: Work,
    ) -> BuildRun:
        command = digest(["rollback", generation, checkpoint])
        replay = self.store.replay(project, run, request, command)
        if replay is not None:
            return replay
        state = self._state(project, run, generation)
        if (
            state.status not in {"ready", "ready_for_verification"}
            or checkpoint not in state.checkpoints
            or checkpoint == state.checkpoint
        ):
            raise ToolError("BUILD_ROLLBACK_PRECONDITION_FAILED", "conflict")
        self.checkpoints(run).open(checkpoint, work)
        # Reopen every implementation claim. A restored source state supplies
        # no proof that a task's current requirement is still implemented.
        tasks = tuple(
            TaskProgress(id=item.id, prerequisites=item.prerequisites) for item in state.tasks
        )
        return self.store.compare_swap(
            state,
            state.changed(status="ready", checkpoint=checkpoint, tasks=tasks),
            request,
            "rolled_back",
            command,
        )

    def collect_workspace(
        self,
        project: UUID,
        run: UUID,
        generation: int,
        request: UUID,
        confirmation: str,
        work: Work,
    ) -> BuildRun:
        command = digest(["collect_workspace", generation, confirmation])
        replay = self.store.replay(project, run, request, command)
        if replay is not None:
            return replay
        state = self._state(project, run, generation)
        if state.status not in {"cancelled", "applied"} or state.fingerprint != confirmation:
            raise ToolError("BUILD_COLLECTION_PRECONDITION_FAILED", "conflict")
        # Every published checkpoint is retained, including all rollback history
        # and trees referenced by execution/verification evidence. Only abandoned
        # unpublished refs and unreferenced objects are reclaimable here.
        pins = frozenset((*state.checkpoints, state.grant.baseline, state.checkpoint))
        self.checkpoints(run).collect(pins, work)
        return self.store.compare_swap(
            state, state.changed(), request, "workspace_collected", command
        )

    def recover_edit(
        self,
        project: UUID,
        run: UUID,
        generation: int,
        request: UUID,
        expected_state: str,
    ) -> BuildRun:
        command = digest(["recover_edit", generation, expected_state])
        replay = self.store.replay(project, run, request, command)
        if replay is not None:
            return replay
        state = self._state(project, run, generation)
        if state.status != "editing" or state.fingerprint != expected_state:
            raise ToolError("BUILD_RECOVERY_PRECONDITION_FAILED", "conflict")
        # Advancing the generation rejects the interrupted publisher's output.
        # Keep charged work and retained immutable objects.
        updated = state.changed(status="ready", pending_request=None, active_task=None)
        return self.store.compare_swap(state, updated, request, "edit_recovered", command)

    def _state(self, project: UUID, run: UUID, generation: int) -> BuildRun:
        state = self.store.get(project, run)
        if state.generation != generation:
            raise ToolError("BUILD_GENERATION_CHANGED", "conflict")
        return state
