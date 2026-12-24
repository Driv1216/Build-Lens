"""Native authority adapters for verification-directed repair.

An interrupted step is settled through the existing native recovery, under request ids derived
from the workflow operation. The workflow therefore still owns the Build afterwards. Any other
change to the Build is external and stops the workflow.

Routing stays in LangGraph. Every concrete step uses an existing native journal, grant,
model preview, candidate edit or verifier. The frozen CheckSpecs never come from the model.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import AbstractContextManager
from time import monotonic
from time import time as wall_clock
from typing import Any
from uuid import UUID, uuid5

from buildlens.application.build_agent import INTERRUPTION_STEPS, interruption_request
from buildlens.application.tools import ToolError, Work, screen_output
from buildlens.domain.agent_runtime import GraphState, RepairPolicy, Workflow
from buildlens.domain.build_agent import RunDiagnostic
from buildlens.domain.source import digest

VERIFICATION_ATTEMPTS = 3
_STOPPED = {
    "failed",
    "scope_changed",
    "budget_exhausted",
    "recovery_required",
    "verified",
    "partially_verified",
}


class RepairServices:
    def __init__(
        self,
        builds: Any,
        verification: Any,
        records: Any,
        agents: Callable[[], AbstractContextManager[Any]],
        *,
        seconds: float = 120,
    ) -> None:
        self.seconds = seconds
        self.builds, self.verification, self.records, self.agents = (
            builds,
            verification,
            records,
            agents,
        )

    @staticmethod
    def _policy(workflow: Workflow) -> RepairPolicy:
        if workflow.spec.repair is None:
            raise ToolError("RUNTIME_REPAIR_POLICY_REQUIRED", "denied")
        return workflow.spec.repair

    def _frozen(self, workflow: Workflow) -> Any:
        return self.verification.store.get(
            workflow.project, workflow.spec.native_run, workflow.spec.verification
        )

    def _history(self, workflow: Workflow) -> list[dict[str, Any]]:
        # No effect payloads escape this native boundary.
        return (
            self.records.operations(workflow)
            if self.records.get(workflow.project, workflow.id)
            else []
        )

    def _current_verification(self, workflow: Workflow, build: Any) -> tuple[UUID, Any]:
        """The session for this candidate. One closed by an unknown effect is replaced, 3 at most.

        A replacement repeats the owner's review and approval, because nothing about the
        abandoned attempt may count as evidence.
        """
        frozen = self._frozen(workflow)
        candidate = "candidate:" + build.checkpoint
        identities = [
            frozen.id
            if build.checkpoint == frozen.scope.checkpoint
            else uuid5(frozen.id, candidate),
            *(
                uuid5(frozen.id, f"{candidate}:attempt:{number}")
                for number in range(2, VERIFICATION_ATTEMPTS + 1)
            ),
        ]
        identity, session = identities[0], None
        for identity in identities:
            try:
                session = self.verification.store.get(
                    workflow.project, workflow.spec.native_run, identity
                )
            except (ToolError, KeyError) as error:
                if isinstance(error, ToolError) and error.code != "VERIFICATION_NOT_FOUND":
                    raise
                return identity, None
            if (
                session.checks != frozen.checks
                or session.obligations != frozen.obligations
                or session.terms != frozen.terms
                or session.scope.environment != frozen.scope.environment
                or session.scope.checkpoint != build.checkpoint
            ):
                raise ToolError("RUNTIME_FROZEN_ORACLE_CHANGED", "conflict")
            if session.status != "cancelled":
                break
        return identity, session

    async def authority(self, workflow: Workflow, *, creating: bool = False) -> None:
        build = await asyncio.to_thread(
            self.builds.store.get, workflow.project, workflow.spec.native_run
        )
        await asyncio.to_thread(self.builds.store.approved_revision, build.grant)
        frozen = await asyncio.to_thread(self._frozen, workflow)
        if (
            workflow.spec.repair is None
            or frozen.scope.checkpoint != workflow.spec.revision
            or workflow.spec.revision not in (*build.checkpoints, build.checkpoint)
            or build.status in {"cancelled", "applied"}
        ):
            raise ToolError("RUNTIME_REPAIR_SCOPE_CHANGED", "conflict")
        if creating:
            if (
                build.checkpoint != frozen.scope.checkpoint
                or build.generation != frozen.build_generation
            ):
                raise ToolError("RUNTIME_REPAIR_INITIAL_SCOPE_CHANGED", "conflict")
            return
        operations = await asyncio.to_thread(self.records.operations, workflow)
        owned = {row["id"] for row in operations}
        owned.update(
            UUID(row["inputs"]["action_request"])
            for row in operations
            if row["inputs"].get("action_request")
        )
        owned.update(
            interruption_request(row["id"], step, build.generation - 1)
            for row in operations
            for step in INTERRUPTION_STEPS
        )
        original = (
            build.checkpoint == frozen.scope.checkpoint
            and build.generation == frozen.build_generation
        )
        if original or await asyncio.to_thread(self.builds.store.latest_request, build) in owned:
            return
        # Verifying the frozen checks elsewhere, for example as jobs, changes only the charge.
        _, session = await asyncio.to_thread(self._current_verification, workflow, build)
        if session is None or session.build_generation != build.generation:
            raise ToolError("RUNTIME_REPAIR_EXTERNAL_BUILD_CHANGE", "conflict")

    async def revision_authority(self, workflow: Workflow, revision: str) -> None:
        build = await asyncio.to_thread(
            self.builds.store.get, workflow.project, workflow.spec.native_run
        )
        known = {workflow.spec.revision}
        for operation in await asyncio.to_thread(self.records.operations, workflow):
            known.add(operation["inputs"].get("checkpoint", workflow.spec.revision))
            if operation["result"]:
                known.add(operation["result"].get("revision", workflow.spec.revision))
        if revision not in known or revision not in (*build.checkpoints, build.checkpoint):
            raise ToolError("RUNTIME_REPAIR_REVISION_UNOWNED", "conflict")

    def _evidence_key(self, session: Any) -> str:
        evidence = getattr(self.verification.runner, "comparison_evidence", None)
        if evidence:
            return str(evidence(session.receipts))
        return str(digest([[str(r.check), r.outcome, r.termination] for r in session.receipts]))

    def _position(self, workflow: Workflow) -> tuple[str, Any, UUID, Any]:
        build = self.builds.store.get(workflow.project, workflow.spec.native_run)
        identity, session = self._current_verification(workflow, build)
        if build.status == "ready":
            agent = build.agent
            if agent is None or agent.phase == "idle":
                if (
                    build.used.get("model_admissions", 0)
                    >= build.grant.budget.work.model_admissions
                    or build.used.get("active_seconds", 0) >= build.grant.budget.work.active_seconds
                ):
                    return "budget_exhausted", build, identity, session
                return "agent_preview", build, identity, session
            if agent.phase == "awaiting_outbound":
                expired = agent.pending is None or agent.pending.expires <= wall_clock()
                return "agent_preview" if expired else "agent_generate", build, identity, session
            if agent.phase == "action_ready":
                action = agent.decision.action
                if (
                    isinstance(action, RunDiagnostic)
                    and action.job.fingerprint not in self._policy(workflow).diagnostic_jobs
                ):
                    return "scope_changed", build, identity, session
                return "agent_advance", build, identity, session
            return (
                (
                    "budget_exhausted"
                    if agent.stop_reason == "model_input_budget_exhausted"
                    else "failed"
                )
                if agent.phase == "paused"
                else "recovery_required",
                build,
                identity,
                session,
            )
        if build.status != "ready_for_verification":
            return "recovery_required", build, identity, session
        if session is None:
            return "repair_prepare", build, identity, session
        if session.status == "approval_required":
            return "verification_approve", build, identity, session
        if session.status == "approved":
            return "verification_advance", build, identity, session
        if session.status == "cancelled":
            return "failed", build, identity, session
        if session.status != "complete":
            return "recovery_required", build, identity, session
        if session.report.status in {"verified", "partially_verified"}:
            return session.report.status, build, identity, session
        try:
            failure = self.verification.repair_failure(
                workflow.project, workflow.spec.native_run, identity
            )
        except ToolError as error:
            if error.code != "BUILD_REPAIR_REQUIRES_OBSERVED_FAILURE":
                raise
            return "failed", build, identity, session
        reopened = [
            row
            for row in self.records.operations(workflow)
            if row["inputs"]["kind"] == "repair_reopen" and row["result"] is not None
        ]
        if any(row["inputs"]["checkpoint"] == build.checkpoint for row in reopened):
            return "failed", build, identity, session
        if len(reopened) >= min(
            self._policy(workflow).max_rounds, build.grant.budget.work.repair_attempts_per_failure
        ):
            return "budget_exhausted", build, identity, session
        key = self.failure_key(failure)
        observed = self._evidence_key(session)
        if any(
            row["inputs"].get("failure_key") == key
            and row["inputs"].get("evidence_key") == observed
            for row in reopened
        ):
            return "failed", build, identity, session
        return "repair_reopen", build, identity, session

    @staticmethod
    def failure_key(failure: dict[str, Any]) -> str:
        return str(
            digest([[f["obligation"], f["outcome"], f["reason"]] for f in failure["failures"]])
        )

    async def inspect(self, workflow: Workflow) -> dict[str, Any]:
        kind, build, identity, session = await asyncio.to_thread(self._position, workflow)
        phase = {
            "agent_preview": "repair_proposal",
            "agent_advance": "repair_action",
            "verification_advance": "runtime",
        }.get(kind, kind)
        pending = ""
        if kind in {"repair_reopen", "repair_prepare", "agent_generate", "verification_approve"}:
            phase = "approval_required"
            pending = (
                str(build.agent.pending.id)
                if kind == "agent_generate"
                else str(identity) + ":" + kind
            )
        return {
            "phase": phase,
            "pending_ref": pending,
            "revision": build.checkpoint,
            "evidence": {str(r.id): r.observations for r in session.receipts} if session else {},
            "findings": {},
        }

    async def preview(self, workflow: Workflow, review: str = "") -> dict[str, Any]:
        kind, build, identity, session = await asyncio.to_thread(self._position, workflow)
        body: dict[str, Any]
        if kind == "agent_generate":
            pending = build.agent.pending
            body = {
                "provider": pending.provider,
                "model": pending.model,
                "body": pending.body,
                "settings": pending.settings,
                "expires": pending.expires,
                "checkpoint": build.checkpoint,
            }
            confirmation = pending.request_digest
        elif kind == "verification_approve":
            body = session.model_dump(mode="json")
            confirmation = session.approval_digest
        elif kind == "repair_reopen":
            failure = await asyncio.to_thread(
                self.verification.repair_failure,
                workflow.project,
                workflow.spec.native_run,
                identity,
            )
            body = {
                "checkpoint": build.checkpoint,
                "grant": build.grant.model_dump(mode="json"),
                "tasks": [t.model_dump(mode="json") for t in build.tasks],
                "failure": failure,
                "frozen_verification": str(workflow.spec.verification),
                "remaining": {
                    k: v - build.used.get(k, 0) for k, v in build.grant.budget.work.limits().items()
                },
            }
            confirmation = self.builds.repair_confirmation(build, str(identity), failure)
        elif kind == "repair_prepare":
            frozen = await asyncio.to_thread(self._frozen, workflow)
            work = Work(monotonic() + 10)
            baseline = await asyncio.to_thread(
                self.builds.checkpoints(workflow.spec.native_run).index, build.grant.baseline, work
            )
            candidate = await asyncio.to_thread(
                self.builds.checkpoints(workflow.spec.native_run).index, build.checkpoint, work
            )
            body = {
                "checkpoint": build.checkpoint,
                "generation": build.generation,
                "verification": str(identity),
                "frozen_verification": str(frozen.id),
                "environment": frozen.scope.environment,
                "checks": [c.model_dump(mode="json") for c in frozen.checks],
                "changed_paths": [
                    p
                    for p in sorted(set(baseline.files) | set(candidate.files))
                    if baseline.files.get(p) != candidate.files.get(p)
                ],
                "material_impact_review": review,
            }
            confirmation = digest(["repair-rebind.v1", body])
        else:
            raise ToolError("RUNTIME_NATIVE_PREVIEW_UNAVAILABLE", "conflict")
        screen_output(body)
        import json

        if len(json.dumps(body).encode()) > 256 * 1024:
            raise ToolError("RUNTIME_NATIVE_PREVIEW_LIMIT", "denied")
        return {
            "kind": kind,
            "body": body,
            "confirmation": confirmation,
            "review_required": kind == "repair_prepare",
            "review": review,
        }

    async def plan(self, workflow: Workflow, state: GraphState) -> dict[str, Any]:
        kind, build, identity, session = await asyncio.to_thread(self._position, workflow)
        if kind in _STOPPED:
            raise ToolError("RUNTIME_REPAIR_NOT_ADMITTED", "conflict")
        inputs = {
            "kind": kind,
            "generation": build.generation,
            "checkpoint": build.checkpoint,
            "verification": str(identity),
            "session_generation": session.generation if session else 0,
            "confirmation": "",
            "pending_ref": "",
            "review": "",
        }
        if kind in {"repair_reopen", "repair_prepare", "agent_generate", "verification_approve"}:
            decision = await asyncio.to_thread(
                self.records.decision, workflow, UUID(state["decision_ref"])
            )
            preview = await self.preview(workflow, decision.review)
            inputs.update(
                confirmation=preview["confirmation"],
                pending_ref=(await self.inspect(workflow))["pending_ref"],
                review=decision.review,
                decision_expires=decision.expires_at.timestamp(),
            )
            if kind == "repair_prepare" and len(decision.review.strip()) < 20:
                raise ToolError("RUNTIME_REPAIR_MATERIAL_REVIEW_REQUIRED", "denied")
        if kind == "repair_reopen":
            failure = self.verification.repair_failure(
                workflow.project, workflow.spec.native_run, identity
            )
            inputs.update(
                failure=failure,
                failure_key=self.failure_key(failure),
                evidence_key=self._evidence_key(session),
            )
        if kind == "agent_preview":
            index = await asyncio.to_thread(
                self.builds.checkpoints(workflow.spec.native_run).index,
                build.checkpoint,
                Work(monotonic() + 10),
            )
            # The candidate may since have deleted or renamed a path the policy names.
            inputs["paths"] = [p for p in self._policy(workflow).paths if p in index.files]
        if kind == "verification_advance":
            await asyncio.to_thread(
                self.verification.admissible,
                workflow.project,
                workflow.spec.native_run,
                identity,
                self.seconds,
            )
        if kind == "agent_advance":
            inputs["action_request"] = str(build.agent.action_request)
        return inputs

    async def execute(
        self, workflow: Workflow, operation: UUID, inputs: dict[str, Any]
    ) -> dict[str, Any]:
        await self.authority(workflow)
        kind, build, identity, session = await asyncio.to_thread(self._position, workflow)
        if (
            kind != inputs["kind"]
            or build.generation != inputs["generation"]
            or build.checkpoint != inputs["checkpoint"]
        ):
            raise ToolError("RUNTIME_REPAIR_ADMISSION_CHANGED", "conflict")
        if inputs.get("confirmation"):
            # Dispatch already consumed the unexpired decision under the database clock.
            preview = await self.preview(workflow, inputs["review"])
            if preview["confirmation"] != inputs["confirmation"]:
                raise ToolError("RUNTIME_REPAIR_DECISION_CHANGED", "conflict")
        project, run = workflow.project, workflow.spec.native_run
        work = Work(monotonic() + self.seconds)
        if kind == "repair_reopen":
            await asyncio.to_thread(
                self.builds.reopen_for_repair,
                project,
                run,
                build.generation,
                operation,
                str(identity),
                inputs["failure"],
                inputs["confirmation"],
            )
        elif kind == "repair_prepare":
            await asyncio.to_thread(
                self.verification.prepare_repaired,
                project,
                run,
                identity,
                workflow.spec.verification,
                build.checkpoint,
                build.generation,
                inputs["review"],
                work,
            )
        elif kind == "verification_approve":
            await asyncio.to_thread(
                self.verification.approve,
                project,
                run,
                identity,
                session.generation,
                operation,
                inputs["confirmation"],
            )
        elif kind == "verification_advance":
            await asyncio.to_thread(
                self.verification.advance,
                project,
                run,
                identity,
                session.generation,
                operation,
                work,
            )
        else:
            with self.agents() as agent:
                if kind == "agent_preview":
                    await agent.preview(
                        project, run, build.generation, operation, tuple(inputs["paths"]), work
                    )
                elif kind == "agent_generate":
                    await agent.generate(
                        project, run, build.generation, operation, inputs["confirmation"], work
                    )
                elif kind == "agent_advance":
                    await asyncio.to_thread(
                        agent.advance, project, run, build.generation, operation, work
                    )
                else:
                    raise ToolError("RUNTIME_REPAIR_OPERATION_UNKNOWN", "denied")
        return await self.inspect(workflow)

    async def reconcile(
        self, workflow: Workflow, operation: UUID, inputs: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Settle one interrupted step and report the legal state it left. Never dispatches."""
        kind, generation = inputs["kind"], inputs["generation"]
        project, run = workflow.project, workflow.spec.native_run
        identity = UUID(inputs["verification"])
        if kind == "repair_prepare":
            await self._reconcile_rebind(workflow, identity, inputs)
        elif kind == "verification_approve":
            command = digest(
                [kind, str(identity), inputs["session_generation"], inputs["confirmation"]]
            )
            await asyncio.to_thread(
                self.verification.reconcile_operation, project, run, identity, operation, command
            )
        elif kind == "verification_advance":
            command = digest([kind, str(identity), inputs["session_generation"]])
            await asyncio.to_thread(
                self.verification.settle_operation, project, run, identity, operation, command
            )
        else:
            command = digest(
                {
                    "repair_reopen": [
                        "repair_reopen",
                        generation,
                        str(identity),
                        inputs.get("failure"),
                        inputs["confirmation"],
                    ],
                    "agent_preview": ["agent_preview", generation, inputs.get("paths", [])],
                    "agent_generate": ["agent_generate", generation, inputs["confirmation"]],
                    "agent_advance": ["agent_advance", generation],
                }[kind]
            )
            try:
                await asyncio.to_thread(self.builds.store.replay, project, run, operation, command)
            except ToolError as error:
                # A pending or failed step is what settlement below resolves.
                if not error.code.startswith(("BUILD_PENDING_", "BUILD_PREVIOUS_")):
                    raise
            if kind != "repair_reopen":
                with self.agents() as agent:
                    await asyncio.to_thread(agent.settle_interrupted, project, run, operation)
        return await self.inspect(workflow)

    async def _reconcile_rebind(
        self, workflow: Workflow, identity: UUID, inputs: dict[str, Any]
    ) -> None:
        try:
            session = await asyncio.to_thread(
                self.verification.store.get, workflow.project, workflow.spec.native_run, identity
            )
        except (ToolError, KeyError) as error:
            if isinstance(error, ToolError) and error.code != "VERIFICATION_NOT_FOUND":
                raise
            return
        expected = digest(
            [
                "repair-impact-review.v1",
                inputs["checkpoint"],
                (await self.preview_rebind_paths(workflow)),
                inputs["review"],
            ]
        )
        if session.scope.material_impact_review != expected:
            raise ToolError("RUNTIME_REPAIR_REBIND_RECOVERY_CHANGED", "conflict")

    async def preview_rebind_paths(self, workflow: Workflow) -> list[str]:
        build = await asyncio.to_thread(
            self.builds.store.get, workflow.project, workflow.spec.native_run
        )
        work = Work(monotonic() + 10)
        baseline = await asyncio.to_thread(
            self.builds.checkpoints(workflow.spec.native_run).index, build.grant.baseline, work
        )
        candidate = await asyncio.to_thread(
            self.builds.checkpoints(workflow.spec.native_run).index, build.checkpoint, work
        )
        return [
            p
            for p in sorted(set(baseline.files) | set(candidate.files))
            if baseline.files.get(p) != candidate.files.get(p)
        ]
