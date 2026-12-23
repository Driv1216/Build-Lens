"""Security and replay invariants for the pinned production graph boundary."""

import asyncio
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import ormsgpack
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command, Interrupt

from buildlens.application.agent_runtime import Driver, NativeWorkflow, construct_graph
from buildlens.domain.agent_runtime import (
    RuntimeConflict,
    Workflow,
    WorkflowSpec,
    initial_state,
    merge_refs,
    validate_state,
)
from buildlens.infrastructure.runtime_serde import RuntimeSerializer


def workflow() -> Workflow:
    return Workflow(
        id=uuid4(),
        project=uuid4(),
        spec=WorkflowSpec(definition="investigation", native_run=uuid4(), revision="a" * 64),
    )


def test_refs_are_deterministic_bounded_and_conflict_detecting() -> None:
    assert merge_refs({"b": "2"}, {"a": "1", "b": "2"}) == {"a": "1", "b": "2"}
    with pytest.raises(RuntimeConflict):
        merge_refs({"a": "1"}, {"a": "2"})
    with pytest.raises(RuntimeConflict):
        merge_refs({}, {str(i): "x" for i in range(129)})


def test_serialization_rejects_both_directions_and_constructor_fallback() -> None:
    serde = RuntimeSerializer()
    for value in (object(), b"secret", {"a": float("nan")}, {1: "bad"}, "x" * 262145):
        with pytest.raises((RuntimeConflict, ValueError)):
            serde.dumps_typed(value)
    for kind in ("json", "pickle", "bytes", "unknown"):
        with pytest.raises(RuntimeConflict):
            serde.loads_typed((kind, b"{}"))
    for code, args in (
        (2, ["os", "system", {"command": "bad"}]),
        (2, ["langgraph.types", "Send", {}]),
        (7, ["a"]),
    ):
        # A denied constructor must raise, not become an ordinary dict/list.
        wire = ormsgpack.packb(ormsgpack.Ext(code, ormsgpack.packb(args)))
        with pytest.raises((RuntimeConflict, ValueError)):
            serde.loads_typed(("msgpack", wire))
    value = (Interrupt(value={"pending_ref": "native:1"}, id="opaque"),)
    assert serde.loads_typed(serde.dumps_typed(value))[0] == value[0]


def test_restored_scope_cannot_change() -> None:
    state = workflow()
    value = initial_state(state)
    validate_state(value, state)
    value["project"] = str(uuid4())
    with pytest.raises(RuntimeConflict):
        validate_state(value, state)


def test_persistent_subgraph_interrupt_is_effect_free_and_resumes_once() -> None:
    async def run() -> None:
        state = workflow()
        results: dict[int, dict[str, Any]] = {}
        dispatched: list[tuple[int, dict[str, Any], UUID | None]] = []

        class Store:
            def guard(self, _: Workflow) -> Workflow:
                return state

            def effect(self, _: Workflow, step: int) -> dict[str, Any] | None:
                return results.get(step)

            def dispatch(
                self, _: Workflow, step: int, inputs: dict[str, Any], decision: UUID | None
            ) -> UUID:
                identity = uuid4()
                dispatched.append((step, inputs, decision))
                results[step] = {"id": identity, "result": None, "inputs": inputs}
                return identity

            def progress(self, _: Workflow, result: dict[str, Any]) -> None:
                pass

            def record(self, _: Workflow, operation: UUID, result: dict[str, Any]) -> None:
                for value in results.values():
                    if value["id"] == operation:
                        value["result"] = result

        class Native:
            async def authority(self, _: Workflow) -> None:
                pass

            async def inspect(self, _: Workflow) -> dict[str, Any]:
                return {"phase": "source"}

            async def plan(self, _: Workflow, s: dict[str, Any]) -> dict[str, Any]:
                return {
                    "kind": "source" if s["step"] == 0 else "approved",
                    "confirmation": "a" if s["step"] else "",
                }

            async def execute(
                self, _: Workflow, operation: UUID, inputs: dict[str, Any]
            ) -> dict[str, Any]:
                if inputs["kind"] == "source":
                    return {"phase": "approval_required", "pending_ref": "native:1"}
                return {"phase": "complete", "pending_ref": ""}

            async def reconcile(self, *args: Any) -> dict[str, Any] | None:
                return None

            async def preview(self, _: Workflow, review: str) -> dict[str, Any]:
                return {"confirmation": "a", "review": review}

            def revision_authority(self, _: Workflow) -> str:
                return state.spec.revision

        async def execute(*args: Any) -> None:
            pass

        saver = InMemorySaver(serde=RuntimeSerializer())
        saver.conn = SimpleNamespace(execute=execute)
        saver.lock = asyncio.Lock()
        native = cast(NativeWorkflow, Native())
        ctx = Driver(state, Store(), native, saver)
        config = {"configurable": {"thread_id": uuid4().hex}, "callbacks": []}
        graph = construct_graph(saver, "investigation")
        await graph.ainvoke(initial_state(state), config, context=ctx, durability="sync")
        snapshot = await graph.aget_state(config, subgraphs=True)
        assert snapshot.interrupts[0].value["pending_ref"] == "native:1"
        assert len(dispatched) == 1
        # Reconstruct the graph object, as after a process restart.
        graph = construct_graph(saver, "investigation")
        await graph.ainvoke(
            Command(resume={snapshot.interrupts[0].id: str(uuid4())}),
            config,
            context=ctx,
            durability="sync",
        )
        assert len(dispatched) == 2
        final = await graph.aget_state(config)
        assert not final.next and final.values["phase"] == "complete"

    asyncio.run(run())
