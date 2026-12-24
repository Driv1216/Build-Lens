"""Adapters to native Investigator and Verify. No provider or VM capability lives in state."""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import UUID

from buildlens.application.runtime_repair import RepairServices
from buildlens.application.tools import ToolError
from buildlens.application.tracing import traced
from buildlens.domain.agent_runtime import GraphState, Workflow
from buildlens.domain.source import digest


class NativeServices:
    def __init__(
        self,
        investigator: Any,
        builds: Any = None,
        verification: Any = None,
        repair: RepairServices | None = None,
        episodes: Any = None,
        *,
        seconds: float = 120,
    ) -> None:
        """``seconds`` bounds one synchronous verification step inside a workflow request."""
        self.investigator, self.builds, self.verification = investigator, builds, verification
        self.repair = repair
        self.episodes = episodes
        self.seconds = seconds

    def _repair(self) -> RepairServices:
        if self.repair is None:
            raise ToolError("RUNTIME_REPAIR_UNAVAILABLE", "unavailable")
        return self.repair

    async def authority(self, workflow: Workflow) -> None:
        project, run = workflow.project, workflow.spec.native_run
        if workflow.spec.exploration is not None:
            if self.episodes is None:
                raise ToolError("RUNTIME_EXPLORATION_UNAVAILABLE", "unavailable")
            await asyncio.to_thread(self.episodes.records, workflow)
        if workflow.spec.repair is not None:
            if self.repair is None:
                raise ToolError("RUNTIME_REPAIR_UNAVAILABLE", "unavailable")
            try:
                await asyncio.to_thread(self._repair().records.get, workflow.project, workflow.id)
                creating = False
            except ToolError as error:
                if error.code != "RUNTIME_NOT_FOUND":
                    raise
                creating = True
            await self._repair().authority(workflow, creating=creating)
            return
        if workflow.spec.definition == "investigation":
            state = await asyncio.to_thread(self.investigator.store.get, project, run)
            if str(state.intent.snapshot_id) != workflow.spec.revision or state.status in {
                "cancelled",
                "stale",
            }:
                raise ToolError("RUNTIME_NATIVE_SCOPE_CHANGED", "conflict")
            actual = await asyncio.to_thread(
                self.investigator.authority, self.investigator._scope(state)
            )
            if actual != state.authorities.get(str(state.intent.snapshot_id)):
                raise ToolError("RUNTIME_NATIVE_AUTHORITY_CHANGED", "conflict")
        else:
            if (
                self.builds is None
                or self.verification is None
                or workflow.spec.verification is None
            ):
                raise ToolError("RUNTIME_VERIFICATION_REQUIRED", "invalid")
            build = await asyncio.to_thread(self.builds.store.get, project, run)
            await asyncio.to_thread(self.builds.store.approved_revision, build.grant)
            if build.checkpoint != workflow.spec.revision or build.status in {
                "cancelled",
                "applied",
            }:
                raise ToolError("RUNTIME_NATIVE_SCOPE_CHANGED", "conflict")
            session = await asyncio.to_thread(
                self.verification.store.get, project, run, workflow.spec.verification
            )
            if session.scope.checkpoint != build.checkpoint:
                raise ToolError("RUNTIME_VERIFICATION_SCOPE_CHANGED", "conflict")

    def _investigation_projection(self, state: Any) -> dict[str, Any]:
        pending = state.pending
        # A consumed request is never sent again. The next slice records its unknown delivery.
        waiting = state.status == "awaiting_approval" and not (
            pending is not None and pending.consumed
        )
        return {
            "phase": "approval_required"
            if waiting
            else "complete"
            if state.status == "completed"
            else "scope_changed"
            if state.status in {"cancelled", "stale"}
            else "source",
            "pending_ref": str(pending.id) if waiting and pending else "",
            "evidence": {item.id: str(item.receipt) for item in state.evidence[:128]},
            "findings": {
                item.id: digest(item.model_dump(mode="json")) for item in state.hypotheses[:128]
            },
        }

    def _verification_projection(self, state: Any) -> dict[str, Any]:
        return {
            "phase": "approval_required"
            if state.status == "approval_required"
            else "recovery_required"
            if state.status == "running"
            else "verified"
            if state.status == "complete" and state.report.status == "verified"
            else "partially_verified"
            if state.status == "complete" and state.report.status == "partially_verified"
            else "failed"
            if state.status in {"complete", "cancelled"}
            else "runtime",
            "pending_ref": str(state.id) if state.status == "approval_required" else "",
            "evidence": {str(item.id): item.observations for item in state.receipts[:128]},
            "findings": {},
        }

    async def revision_authority(self, workflow: Workflow, revision: str) -> None:
        await self._repair().revision_authority(workflow, revision)

    async def preview(self, workflow: Workflow, review: str = "") -> dict[str, Any]:
        if workflow.spec.repair is not None:
            return await self._repair().preview(workflow, review)
        if workflow.spec.exploration is not None and not await asyncio.to_thread(
            self.episodes.result, workflow
        ):
            return await asyncio.to_thread(self.episodes.preview, workflow)
        if workflow.spec.definition == "investigation":
            value = await self.investigator.preview(workflow.project, workflow.spec.native_run)
            return {
                "kind": "investigation_approve",
                "body": value,
                "confirmation": value["digest"],
                "review_required": False,
                "review": "",
            }
        state = await asyncio.to_thread(
            self.verification.store.get,
            workflow.project,
            workflow.spec.native_run,
            workflow.spec.verification,
        )
        return {
            "kind": "verification_approve",
            "body": state.model_dump(mode="json"),
            "confirmation": state.approval_digest,
            "review_required": False,
            "review": "",
        }

    async def inspect(self, workflow: Workflow) -> dict[str, Any]:
        if workflow.spec.repair is not None:
            return await self._repair().inspect(workflow)
        if workflow.spec.exploration is not None and not await asyncio.to_thread(
            self.episodes.result, workflow
        ):
            parent = await asyncio.to_thread(
                self.investigator.store.get, workflow.project, workflow.spec.native_run
            )
            if parent.runtime_execution:
                return {
                    "phase": "recovery_required",
                    "pending_ref": "",
                    "evidence": {},
                    "findings": {},
                }
            value = await asyncio.to_thread(self.episodes.preview, workflow)
            return {
                "phase": "approval_required",
                "pending_ref": value["pending_ref"],
                "evidence": {},
                "findings": {},
            }
        if workflow.spec.definition == "investigation":
            return self._investigation_projection(
                await asyncio.to_thread(
                    self.investigator.store.get, workflow.project, workflow.spec.native_run
                )
            )
        state = await asyncio.to_thread(
            self.verification.store.get,
            workflow.project,
            workflow.spec.native_run,
            workflow.spec.verification,
        )
        return self._verification_projection(state)

    @traced("runtime_native.plan")
    async def plan(self, workflow: Workflow, state: GraphState) -> dict[str, Any]:
        if workflow.spec.repair is not None:
            return await self._repair().plan(workflow, state)
        project, run = workflow.project, workflow.spec.native_run
        if workflow.spec.exploration is not None and not await asyncio.to_thread(
            self.episodes.result, workflow
        ):
            value = await asyncio.to_thread(self.episodes.preview, workflow)
            return {
                "kind": "investigation_episode",
                "generation": value["body"]["generation"],
                "seconds": value["body"]["seconds"],
                "pending_ref": value["pending_ref"],
                "confirmation": value["confirmation"],
            }
        if workflow.spec.definition == "investigation":
            current = await asyncio.to_thread(self.investigator.store.get, project, run)
            pending = current.pending if current.status == "awaiting_approval" else None
            if pending is not None and pending.consumed:
                pending = None
            if pending and not state["decision_ref"]:
                raise ToolError("RUNTIME_NATIVE_APPROVAL_REQUIRED", "denied")
            return {
                "kind": "investigation_approve" if pending else "investigation_slice",
                "generation": current.checkpoint,
                "pending_ref": str(pending.id) if pending else "",
                "confirmation": pending.digest if pending else "",
            }
        current = await asyncio.to_thread(
            self.verification.store.get, project, run, workflow.spec.verification
        )
        if current.status not in {"approval_required", "approved"}:
            raise ToolError("RUNTIME_NATIVE_RECOVERY_REQUIRED", "conflict")
        pending = current.status == "approval_required"
        if not pending:
            await asyncio.to_thread(
                self.verification.admissible, project, run, current.id, self.seconds
            )
        return {
            "kind": "verification_approve" if pending else "verification_advance",
            "generation": current.generation,
            "pending_ref": str(current.id) if pending else "",
            "confirmation": current.approval_digest if pending else "",
        }

    @traced("runtime_native.execute")
    async def execute(
        self, workflow: Workflow, operation: UUID, inputs: dict[str, Any]
    ) -> dict[str, Any]:
        from time import monotonic

        from buildlens.application.tools import Work

        if workflow.spec.repair is not None:
            return await self._repair().execute(workflow, operation, inputs)
        project, run, generation = workflow.project, workflow.spec.native_run, inputs["generation"]
        await self.authority(workflow)
        kind = inputs["kind"]
        if kind == "investigation_episode":
            await asyncio.to_thread(self.episodes.execute, workflow, operation, inputs)
            return self._investigation_projection(
                await asyncio.to_thread(self.investigator.store.get, project, run)
            )
        if kind == "investigation_slice":
            state = await asyncio.to_thread(
                self.investigator.slice, project, run, generation, operation, None, True
            )
            return self._investigation_projection(state)
        if kind == "investigation_approve":
            state = await self.investigator.approve(
                project, run, generation, operation, inputs["confirmation"]
            )
            return self._investigation_projection(state)
        if kind == "verification_approve":
            state = await asyncio.to_thread(
                self.verification.approve,
                project,
                run,
                workflow.spec.verification,
                generation,
                operation,
                inputs["confirmation"],
            )
        elif kind == "verification_advance":
            state = await asyncio.to_thread(
                self.verification.advance,
                project,
                run,
                workflow.spec.verification,
                generation,
                operation,
                Work(monotonic() + self.seconds),
            )
        else:
            raise ToolError("RUNTIME_OPERATION_UNAVAILABLE", "denied")
        return self._verification_projection(state)

    @traced("runtime_native.reconcile")
    async def reconcile(
        self, workflow: Workflow, operation: UUID, inputs: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Settle one interrupted effect natively and report the state it left.

        Nothing is dispatched again. An effect that never began leaves its approval or budget as
        it was, so the projection simply offers that step again under a new operation.
        """
        if workflow.spec.repair is not None:
            return await self._repair().reconcile(workflow, operation, inputs)
        project, run = workflow.project, workflow.spec.native_run
        kind, generation = inputs["kind"], inputs["generation"]
        if kind == "investigation_episode":
            if await asyncio.to_thread(self.episodes.reconcile, workflow, operation, inputs):
                return self._investigation_projection(
                    await asyncio.to_thread(self.investigator.store.get, project, run)
                )
            return None
        if kind.startswith("investigation_"):
            completed = await asyncio.to_thread(
                self.investigator.store.operation_published, project, run, operation, kind
            )
            current = await asyncio.to_thread(self.investigator.store.get, project, run)
            if completed and current.outstanding:
                return None
            # An unpublished slice keeps its reservation. The next slice charges it in full.
            return None if current.runtime_execution else self._investigation_projection(current)
        session = workflow.spec.verification
        if kind.endswith("approve"):
            command = digest(
                ["verification_approve", str(session), generation, inputs["confirmation"]]
            )
            await asyncio.to_thread(
                self.verification.reconcile_operation, project, run, session, operation, command
            )
        else:
            command = digest(["verification_advance", str(session), generation])
            await asyncio.to_thread(
                self.verification.settle_operation, project, run, session, operation, command
            )
        state = await asyncio.to_thread(self.verification.store.get, project, run, session)
        return self._verification_projection(state) if state.status != "running" else None

    async def cancel(self, workflow: Workflow, request: UUID) -> None:
        project, run = workflow.project, workflow.spec.native_run
        if workflow.spec.repair is not None:
            _, current_session = await asyncio.to_thread(
                self._repair()._current_verification,
                workflow,
                await asyncio.to_thread(self.builds.store.get, project, run),
            )
        else:
            current_session = None
        if workflow.spec.definition == "investigation":
            current = await asyncio.to_thread(self.investigator.store.get, project, run)
            if current.status not in {"cancelled", "completed", "stale"}:
                await asyncio.to_thread(
                    self.investigator.control, project, run, current.checkpoint, request, "cancel"
                )
            if workflow.spec.exploration is not None and current.runtime_execution is not None:
                build = await asyncio.to_thread(
                    self.builds.store.get, project, workflow.spec.exploration.build_run
                )
                if build.execution is not None and build.execution.id == current.runtime_execution:
                    stopped = await asyncio.to_thread(
                        self.episodes.diagnostics.executor.fence,
                        build.execution.scope,
                        build.execution.id,
                    )
                    if not stopped:
                        raise ToolError("RUNTIME_PHYSICAL_RECOVERY_REQUIRED", "conflict")
        elif self.builds is not None:
            current = await asyncio.to_thread(self.builds.store.get, project, run)
            if current.status not in {"cancelled", "applied"}:
                await asyncio.to_thread(
                    self.builds.cancel, project, run, current.generation, request
                )
            session = current_session or await asyncio.to_thread(
                self.verification.store.get, project, run, workflow.spec.verification
            )
            executions = [session.pending_execution] if session.pending_execution else []
            if session.pending_batch is not None:
                executions += [item.execution for item in session.pending_batch.shards]
            stopped = [
                await asyncio.to_thread(self.verification.runner.fence, session.scope, execution)
                for execution in executions
            ]
            if not all(stopped):
                raise ToolError("RUNTIME_PHYSICAL_RECOVERY_REQUIRED", "conflict")
