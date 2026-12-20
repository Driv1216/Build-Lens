"""Execution is a separate axis: a successful process does not verify a requirement."""

import base64
from collections.abc import Callable
from math import ceil
from time import monotonic
from typing import Protocol
from uuid import UUID

from buildlens.application.builds import BuildService
from buildlens.application.tools import ToolError, Work
from buildlens.application.tracing import traced
from buildlens.domain.build_budget import VMBudget
from buildlens.domain.build_execution import DiagnosticRecord, GuestJob, PendingExecution
from buildlens.domain.build_run import BuildRun
from buildlens.domain.build_verification import (
    CheckSpec,
    EvidenceBasis,
    ExecutionReceipt,
    VerificationObligation,
    VerificationScope,
)
from buildlens.domain.build_workspace import Checkpoint
from buildlens.domain.runtime_exploration import ServiceJob
from buildlens.domain.source import digest


class GuestExecutor(Protocol):
    @property
    def environment(self) -> str: ...
    @property
    def resources(self) -> VMBudget: ...
    def execute(
        self,
        scope: VerificationScope,
        execution: UUID,
        tree: Checkpoint,
        job: GuestJob | ServiceJob,
        work: Work,
        cancelled: Callable[[], bool],
    ) -> dict[str, object]: ...
    def fence(self, scope: VerificationScope, execution: UUID) -> bool: ...


class Signer(Protocol):
    def issue(
        self,
        scope: VerificationScope,
        check: CheckSpec,
        outcome: str,
        termination: str,
        observations: str,
        basis: EvidenceBasis,
    ) -> ExecutionReceipt: ...


class Diagnostics:
    def __init__(
        self, builds: BuildService, executor: GuestExecutor, sign: Callable[..., ExecutionReceipt]
    ) -> None:
        self.builds, self.executor, self.sign = builds, executor, sign

    @traced("build_diagnostics.run")
    def run(
        self,
        project: UUID,
        run: UUID,
        generation: int,
        request: UUID,
        job: GuestJob | ServiceJob,
        work: Work,
        parent_cancelled: Callable[[], bool] = lambda: False,
    ) -> BuildRun:
        command = digest(["diagnostic", generation, job.fingerprint])
        replay = self.builds.store.replay(project, run, request, command)
        if replay is not None:
            return replay
        state = self.builds.store.get(project, run)
        if state.generation != generation or state.status not in {
            "ready",
            "ready_for_verification",
        }:
            raise ToolError("DIAGNOSTIC_STATE_CHANGED", "conflict")
        revision = self.builds.store.approved_revision(state.grant)
        if revision.visual and revision.visual.mode == "diagnostic":
            from buildlens.application.visual_coverage import Coverage

            if (
                not isinstance(job, ServiceJob)
                or not job.scenario.visual
                or state.checkpoint != state.grant.baseline
                or Coverage(
                    snapshot=revision.intent.snapshot_id,
                    strategy=state.grant.strategy,
                    diagnostic_job=job.fingerprint,
                ).attachment()
                != revision.visual
            ):
                raise ToolError("DIAGNOSTIC_JOB_NOT_APPROVED", "denied")
        elif isinstance(job, ServiceJob) and job.scenario.visual:
            # Editing runs can observe only exact journeys bound by their approved manifest.
            from buildlens.infrastructure.persistence.visual import authorize_coverage

            sessions = getattr(self.builds.store, "sessions", None)
            if sessions is None or not revision.visual:
                raise ToolError("DIAGNOSTIC_JOB_NOT_APPROVED", "denied")
            with sessions.begin() as session:
                coverage = authorize_coverage(session, project, revision, state.grant.strategy)
                if not coverage or job.fingerprint not in {v.scenario for v in coverage.predicates}:
                    raise ToolError("DIAGNOSTIC_JOB_NOT_APPROVED", "denied")
        if isinstance(job, ServiceJob):
            admit = getattr(self.executor, "admit_service", None)
            if not callable(admit):
                raise ToolError("BROWSER_PROFILE_NOT_QUALIFIED", "unavailable")
            admit(job)
            if (
                job.scenario.visual
                and min(
                    job.seconds + 15,
                    work.remaining(),
                    state.grant.budget.work.active_seconds - state.used.get("active_seconds", 0),
                )
                < getattr(self.executor, "visual_seconds", lambda: 151)()
            ):
                raise ToolError("VISUAL_DEADLINE_INSUFFICIENT", "denied")
        if any(
            value > getattr(state.grant.budget.vm, key)
            for key, value in self.executor.resources.model_dump().items()
        ):
            raise ToolError("DIAGNOSTIC_VM_PROFILE_EXCEEDS_GRANT", "denied")
        allowance = min(
            job.seconds + 15,
            ceil(work.remaining()),
            state.grant.budget.work.active_seconds - state.used.get("active_seconds", 0),
        )
        used = dict(state.used)
        used["diagnostic_jobs"] = used.get("diagnostic_jobs", 0) + 1
        used["output_bytes"] = used.get("output_bytes", 0) + job.output_bytes
        if (
            allowance <= 0
            or used["diagnostic_jobs"] > state.grant.budget.work.diagnostic_jobs
            or used["output_bytes"] > state.grant.budget.work.output_bytes
        ):
            raise ToolError("DIAGNOSTIC_BUDGET_EXHAUSTED", "denied")
        used["active_seconds"] = used.get("active_seconds", 0) + allowance
        scope = VerificationScope(
            project=project,
            run=run,
            checkpoint=state.checkpoint,
            input_manifest=state.checkpoint,
            environment=self.executor.environment,
            specification=digest(["diagnostic.v1", job.fingerprint]),
            material_impact_resolved=False,
        )
        reserved = state.changed(
            status="executing",
            used=used,
            pending_request=request,
            execution=PendingExecution(id=request, scope=scope, job=job, prior_status=state.status),
        )
        self.builds.store.compare_swap(state, reserved, request, "diagnostic_reserved", command)
        began = monotonic()
        try:
            tree = self.builds.checkpoints(run).open(state.checkpoint, work)
            result = self.executor.execute(
                scope,
                request,
                tree,
                job,
                work.child(allowance),
                lambda: parent_cancelled() or self.builds.store.get(project, run) != reserved,
            )
            stdout = base64.b64decode(str(result["stdout"]), validate=True)
            stderr = base64.b64decode(str(result["stderr"]), validate=True)
            outcome = str(result["outcome"])
            code = int(str(result["code"]))
            check = CheckSpec(
                id="registered-execution",
                obligation=VerificationObligation(
                    id="execution",
                    origin="repository_policy",
                    property_class="toolchain",
                    property="Registered process termination",
                ),
                recipe=job.fingerprint,
                oracle=digest("native-exit.v1"),
                selectors=digest(job.target),
                assertion="Observe process exit only",
                evidence_kind="supervised_execution",
            )
            receipt = self.sign(
                scope,
                check,
                "satisfied"
                if outcome == "exit" and code == 0
                else "violated"
                if outcome == "exit"
                else "unresolved",
                "completed"
                if outcome == "exit"
                else "timeout"
                if outcome == "deadline"
                else "cancelled"
                if outcome == "cancelled"
                else "unknown",
                digest(result),
                EvidenceBasis(observation_source="host"),
            )
            if (
                isinstance(job, ServiceJob)
                and job.scenario.visual
                and outcome == "exit"
                and code == 0
            ):
                from buildlens.infrastructure.persistence.visual import observe

                sessions = getattr(self.builds.store, "sessions", None)
                if sessions is None:
                    raise ToolError("VISUAL_STORE_REQUIRED", "denied")
                with sessions.begin() as session:
                    observe(session, project, run, revision.intent.snapshot_id, job, result)
            record = DiagnosticRecord(
                id=request,
                job=job,
                receipt=receipt,
                exit_code=code,
                truncated=bool(result["truncated"]),
                stdout_bytes=len(stdout),
                stderr_bytes=len(stderr),
            )
            getattr(self.executor, "retain_receipt", lambda *_: None)(request, receipt)
            used["active_seconds"] -= allowance - min(allowance, ceil(monotonic() - began))
            probes = result.get("probes", [])
            probe_bytes = (
                sum(len(base64.b64decode(str(item["body"]), validate=True)) for item in probes)
                if isinstance(probes, list)
                else 0
            )
            used["output_bytes"] -= max(
                0, job.output_bytes - len(stdout) - len(stderr) - probe_bytes
            )
            return self.builds.store.compare_swap(
                reserved,
                reserved.changed(
                    status=state.status,
                    execution=None,
                    pending_request=None,
                    used=used,
                    diagnostics=(*state.diagnostics[-31:], record),
                ),
                request,
                "diagnostic_completed",
                command,
            )
        except (ToolError, ValueError, OSError):
            stopped = self.executor.fence(scope, request)
            current = self.builds.store.get(project, run)
            if current == reserved:
                used["active_seconds"] -= allowance - min(allowance, ceil(monotonic() - began))
                failed = reserved.changed(
                    status=state.status if stopped else "recovery_required",
                    execution=None if stopped else reserved.execution,
                    pending_request=None if stopped else request,
                    used=used,
                )
                self.builds.store.compare_swap(
                    reserved, failed, request, "diagnostic_failed", command
                )
            raise

    @traced("build_diagnostics.recover")
    def recover(
        self, project: UUID, run: UUID, generation: int, request: UUID, confirmation: str
    ) -> BuildRun:
        state = self.builds.store.get(project, run)
        if (
            state.generation != generation
            or state.fingerprint != confirmation
            or state.execution is None
            or state.status not in {"recovery_required", "executing", "cancelled"}
        ):
            raise ToolError("DIAGNOSTIC_RECOVERY_CHANGED", "conflict")
        pending = state.execution
        if not self.executor.fence(pending.scope, pending.id):
            raise ToolError("DIAGNOSTIC_PHYSICAL_WORK_PENDING", "busy")
        return self.builds.store.compare_swap(
            state,
            state.changed(
                status="cancelled" if state.status == "cancelled" else pending.prior_status,
                execution=None,
                pending_request=None,
            ),
            request,
            "diagnostic_recovered",
            digest(["diagnostic_recovered", generation, confirmation]),
        )
