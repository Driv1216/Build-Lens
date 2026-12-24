"""AgentRuntime port and bounded production LangGraph definitions.

The graph chooses transitions. Every effect is admitted and reopened by native identity.
The only externally supplied graph command is a scoped native decision reference.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Protocol, cast
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, RetryPolicy, interrupt
from langsmith import tracing_context

from buildlens.application.tools import ToolError
from buildlens.application.tracing import traced
from buildlens.domain.agent_runtime import (
    TERMINAL_PHASES,
    GraphState,
    RuntimeConflict,
    Workflow,
    WorkflowSpec,
    initial_state,
    validate_state,
    validate_update,
)
from buildlens.domain.source import digest

# The decision was never consumed, so the operator can simply be asked again.
STALE_DECISIONS = frozenset(
    {
        "RUNTIME_DECISION_STALE",
        "RUNTIME_DECISION_UNKNOWN",
        "RUNTIME_REPAIR_MATERIAL_REVIEW_REQUIRED",
    }
)


class AgentRuntime(Protocol):
    async def create(self, project: UUID, spec: WorkflowSpec, request: UUID) -> Workflow: ...
    async def inspect(self, project: UUID, run: UUID) -> Workflow: ...
    async def advance(
        self,
        project: UUID,
        run: UUID,
        generation: int,
        request: UUID,
        decision: UUID | None = None,
        recover: bool = False,
    ) -> Workflow: ...
    async def cancel(
        self, project: UUID, run: UUID, generation: int, request: UUID
    ) -> Workflow: ...


class NativeWorkflow(Protocol):
    async def preview(self, workflow: Workflow, review: str = "") -> dict[str, Any]: ...
    async def revision_authority(self, workflow: Workflow, revision: str) -> None: ...
    async def authority(self, workflow: Workflow) -> None: ...
    async def inspect(self, workflow: Workflow) -> dict[str, Any]: ...
    async def plan(self, workflow: Workflow, state: GraphState) -> dict[str, Any]: ...
    async def execute(
        self, workflow: Workflow, operation: UUID, inputs: dict[str, Any]
    ) -> dict[str, Any]: ...
    async def reconcile(
        self, workflow: Workflow, operation: UUID, inputs: dict[str, Any]
    ) -> dict[str, Any] | None: ...
    async def cancel(self, workflow: Workflow, request: UUID) -> None: ...


@dataclass
class Driver:
    workflow: Workflow
    store: Any
    native: NativeWorkflow
    saver: Any

    async def guard(self, state: GraphState) -> None:
        validate_state(state, self.workflow)
        await asyncio.to_thread(self.store.guard, self.workflow)
        await self.native.authority(self.workflow)
        if self.workflow.version == "runtime.v2":
            await self.native.revision_authority(self.workflow, state["revision"])
        # Probe the very connection that owns the lock before crossing any effect boundary.
        async with self.saver.lock:
            await self.saver.conn.execute("SELECT 1")


def construct_graph(saver: Any, definition: str, version: str = "runtime.v1") -> Any:
    async def resolve(state: GraphState, runtime: Runtime[Driver]) -> dict[str, Any]:
        await runtime.context.guard(state)
        result = await runtime.context.native.inspect(runtime.context.workflow)
        validate_update(result, runtime.context.workflow.version)
        return cast(dict[str, Any], result)

    async def acquire(state: GraphState, runtime: Runtime[Driver]) -> dict[str, Any]:
        ctx = runtime.context
        await ctx.guard(state)
        step = state["step"]
        if step >= state["limit"]:
            return {"phase": "budget_exhausted", "pending_ref": ""}
        prior = await asyncio.to_thread(ctx.store.effect, ctx.workflow, step)
        if prior is not None:
            result = prior["result"]
            if result is None:
                # Re-entry never dispatches an uncertain effect.
                # Native replay may prove publication.
                result = await ctx.native.reconcile(ctx.workflow, prior["id"], prior["inputs"])
                if result is None:
                    raise RuntimeConflict("RUNTIME_UNCERTAIN_EFFECT")
                validate_update(result, ctx.workflow.version)
                await asyncio.to_thread(ctx.store.record, ctx.workflow, prior["id"], result)
        else:
            # Native work may have moved on outside this graph, for example in a verification job.
            current = await ctx.native.inspect(ctx.workflow)
            validate_update(current, ctx.workflow.version)
            if current["phase"] in TERMINAL_PHASES or (
                current["phase"] == "approval_required" and not state["decision_ref"]
            ):
                await asyncio.to_thread(ctx.store.progress, ctx.workflow, current)
                return {**current, "decision_ref": ""}
            try:
                inputs = await ctx.native.plan(ctx.workflow, state)
                await ctx.guard(state)
                decision = UUID(state["decision_ref"]) if inputs.get("confirmation") else None
                operation = await asyncio.to_thread(
                    ctx.store.dispatch, ctx.workflow, step, inputs, decision
                )
            except ToolError as error:
                if error.code not in STALE_DECISIONS:
                    raise
                return {**current, "decision_ref": ""}
            result = await ctx.native.execute(ctx.workflow, operation, inputs)
            validate_update(result, ctx.workflow.version)
            await asyncio.to_thread(ctx.store.record, ctx.workflow, operation, result)
        validate_update(result, ctx.workflow.version)
        await ctx.guard(state)
        await asyncio.to_thread(ctx.store.progress, ctx.workflow, result)
        return {**result, "step": step + 1, "decision_ref": ""}

    async def approval(state: GraphState, runtime: Runtime[Driver]) -> dict[str, Any]:
        await runtime.context.guard(state)
        # No effect before interrupt. Re-execution of this node is intentionally safe.
        value = interrupt({"pending_ref": state["pending_ref"], "phase": state["phase"]})
        if type(value) is not str:
            raise RuntimeConflict("RUNTIME_DECISION_REFERENCE_REQUIRED")
        UUID(value)
        return {"decision_ref": value}

    async def pace(state: GraphState, runtime: Runtime[Driver]) -> dict[str, Any]:
        await runtime.context.guard(state)
        # One bounded native acquisition per explicit advance. Resume cannot carry state updates.
        value = interrupt({"phase": "continue", "pending_ref": ""})
        if value != "advance":
            raise RuntimeConflict("RUNTIME_ADVANCE_REQUIRED")
        return {"phase": "resolve"}

    def route(state: GraphState) -> str:
        if state["phase"] == "approval_required":
            return "approval"
        if state["phase"] in TERMINAL_PHASES:
            return "__end__"
        if state["phase"] == "recovery_required":
            raise RuntimeConflict("RUNTIME_NATIVE_RECOVERY_REQUIRED")
        return "acquire"

    # checkpointer=None inherits the parent saver with per-invocation namespaces.
    acquisition = StateGraph(GraphState, context_schema=Driver)
    acquisition.add_node("acquire", acquire)
    acquisition.add_node("approval", approval)
    acquisition.add_edge(START, "acquire")
    acquisition.add_conditional_edges(
        "acquire", lambda s: "approval" if s["phase"] == "approval_required" else END
    )
    acquisition.add_edge("approval", "acquire")
    subgraph = acquisition.compile(checkpointer=None)

    graph = StateGraph(GraphState, context_schema=Driver)
    graph.add_node(
        "resolve",
        resolve,
        retry_policy=RetryPolicy(
            max_attempts=2,
            initial_interval=0.1,
            jitter=False,
            retry_on=(TimeoutError, ConnectionError),
        ),
    )
    graph.add_node("acquire", subgraph)
    graph.add_node("approval", approval)
    graph.add_node("pace", pace)
    graph.add_edge(START, "resolve")
    graph.add_conditional_edges("resolve", route)
    graph.add_conditional_edges(
        "acquire",
        lambda s: END if s["phase"] in TERMINAL_PHASES else "pace",
    )
    graph.add_edge("approval", "acquire")
    graph.add_edge("pace", "resolve")
    return graph.compile(
        checkpointer=saver,
        name=f"buildlens_{definition}_v1"
        if version == "runtime.v1"
        else f"buildlens_{definition}_{version.split('.')[-1]}",
    )


class LangGraphRuntime:
    versions = {
        ("investigation", "runtime.v1"),
        ("investigation", "runtime.v3"),
        ("verification_repair", "runtime.v1"),
        ("verification_repair", "runtime.v2"),
    }

    def __init__(
        self,
        store: Any,
        native: NativeWorkflow,
        saver_dsn: str,
        owner_dsn: str,
        *,
        install_bytes: int = 4 * 1024**3,
        project_bytes: int = 1024**3,
        timeout: float = 150,
    ) -> None:
        self.store, self.native = store, native
        self.saver_dsn, self.owner_dsn = saver_dsn, owner_dsn
        self.install_bytes, self.project_bytes, self.timeout = install_bytes, project_bytes, timeout

    @traced("agent_runtime.create")
    async def create(self, project: UUID, spec: WorkflowSpec, request: UUID) -> Workflow:
        provisional = Workflow(
            id=request,
            project=project,
            spec=spec,
            version="runtime.v3"
            if spec.exploration is not None
            else "runtime.v2"
            if spec.repair is not None
            else "runtime.v1",
        )
        await self.native.authority(provisional)
        return await asyncio.to_thread(self.store.create, project, spec, request)

    async def inspect(self, project: UUID, run: UUID) -> Workflow:
        return await asyncio.to_thread(self.store.get, project, run)

    @traced("agent_runtime.advance")
    async def advance(
        self,
        project: UUID,
        run: UUID,
        generation: int,
        request: UUID,
        decision: UUID | None = None,
        recover: bool = False,
    ) -> Workflow:
        from buildlens.infrastructure.runtime_checkpoints import reserve, saver_session

        before = await self.inspect(project, run)
        if (before.spec.definition, before.version) not in self.versions:
            # Do not reinterpret old checkpoints under the latest graph.
            raise RuntimeConflict("RUNTIME_VERSION_UNAVAILABLE")
        thread = await asyncio.to_thread(self.store.thread, before)
        # Acquire physical driver lock before native generation admission.
        async with saver_session(self.saver_dsn, thread) as saver:
            command = digest(["recover" if recover else "advance", generation, str(decision)])
            duplicate = await asyncio.to_thread(
                self.store.replay_intent, project, run, request, command
            )
            if duplicate is not None:
                return cast(Workflow, duplicate)
            if before.pending_ref and decision is None and not recover:
                raise RuntimeConflict("RUNTIME_APPROVAL_REQUIRED")
            if decision is not None:
                await asyncio.to_thread(self.store.check_decision, before, decision)
            await reserve(
                self.owner_dsn,
                thread,
                str(project),
                install_limit=self.install_bytes,
                project_limit=self.project_bytes,
            )
            state, replay = await asyncio.to_thread(
                self.store.begin, project, run, generation, request, command, recover
            )
            if replay:
                return cast(Workflow, state)
            try:
                with tracing_context(enabled=False):
                    config = {
                        "configurable": {"thread_id": thread},
                        "callbacks": [],
                        "recursion_limit": 32,
                    }
                    graph = construct_graph(saver, state.spec.definition, state.version)
                    snapshot = await graph.aget_state(config, subgraphs=True)
                    ctx = Driver(state, self.store, self.native, saver)
                    if snapshot.values:
                        validate_state(snapshot.values, state)
                        await ctx.guard(snapshot.values)
                        pending = snapshot.interrupts
                        if pending:
                            if state.pending_ref:
                                if decision is None:
                                    raise RuntimeConflict("RUNTIME_APPROVAL_REQUIRED")
                                supplied = str(decision)
                            else:
                                if decision is not None:
                                    raise RuntimeConflict("RUNTIME_UNEXPECTED_DECISION")
                                supplied = "advance"
                            arg: Any = Command(resume={pending[0].id: supplied})
                        else:
                            if decision is not None:
                                raise RuntimeConflict("RUNTIME_UNEXPECTED_DECISION")
                            arg = None
                    else:
                        if decision is not None:
                            raise RuntimeConflict("RUNTIME_UNEXPECTED_DECISION")
                        arg = initial_state(state)
                    async with asyncio.timeout(self.timeout):
                        await graph.ainvoke(arg, config, context=ctx, durability="sync")
                    current = await graph.aget_state(config, subgraphs=True)
                    restored = validate_state(current.values, state)
                    await ctx.guard(restored)
                    # The suspended subgraph's pending reference is carried by its interrupt.
                    pending_ref = ""
                    phase = restored["phase"]
                    for item in current.interrupts:
                        if isinstance(item.value, dict):
                            pending_ref = item.value.get("pending_ref", "")
                            phase = item.value.get("phase", phase)
                    return await asyncio.to_thread(
                        self.store.publish,
                        state,
                        "paused" if current.next else "complete",
                        phase,
                        pending_ref,
                    )
            except BaseException:
                await asyncio.shield(
                    asyncio.to_thread(
                        self.store.publish,
                        state,
                        "recovery_required",
                        "native_reconciliation_required",
                    )
                )
                raise

    @traced("agent_runtime.cancel")
    async def cancel(self, project: UUID, run: UUID, generation: int, request: UUID) -> Workflow:
        # Admission closes durably before native cancellation signals the bounded worker.
        result = await asyncio.to_thread(self.store.cancel, project, run, generation, request)
        await self.native.cancel(result, request)
        return cast(Workflow, result)
