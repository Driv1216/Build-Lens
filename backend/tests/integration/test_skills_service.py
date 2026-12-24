"""Service invariants of skill runs: a step runs at most once, no step starts after a
revocation or a cancel, and every crash point leaves a run that can be finished."""

import asyncio
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine

from buildlens.domain.external import ExternalError
from buildlens.domain.skills import SETTLED_STEPS, TERMINAL_RUN_STATES
from tests.external_support import TERMINAL, Crash
from tests.skills_support import CHECK, FIRST, NOTES, SECOND, SkillWorld, codes, states

pytestmark = pytest.mark.integration
GRACE = 200


@pytest.fixture
def world(pg_engine: Engine, tmp_path: Path) -> SkillWorld:
    return SkillWorld(pg_engine, tmp_path)


def run(work: Callable[[], Awaitable[None]]) -> None:
    asyncio.run(work())  # type: ignore[arg-type]


def raising(error: BaseException) -> Callable[..., Any]:
    def fault(*_: object) -> Any:
        raise error

    return fault


def test_every_native_step_runs_once_and_the_run_finishes(world: SkillWorld) -> None:
    async def work() -> None:
        await world.start()
        done = await world.finish()
        assert done["state"] == "completed" and done["verification"] == "passed"
        assert states(done) == ["satisfied"] * 4
        assert world.calls == [FIRST, SECOND]

    run(work)


def test_concurrent_advances_run_a_step_once(world: SkillWorld) -> None:
    async def work() -> None:
        view = await world.start()
        request = uuid4()
        one, two = world.service, world.process()
        results = await asyncio.gather(
            *(
                service.advance(
                    world.project,
                    TERMINAL,
                    UUID(str(view["id"])),
                    ident,
                    int(str(view["revision"])),
                    None,
                )
                for service in (one, two)
                for ident in (request, uuid4())
            ),
            return_exceptions=True,
        )
        assert sum(isinstance(item, dict) for item in results) >= 1
        assert all(isinstance(item, dict | ExternalError) for item in results)
        assert world.calls == [FIRST]

    run(work)


def test_a_repeated_request_returns_its_first_result(world: SkillWorld) -> None:
    async def work() -> None:
        view = await world.start()
        request = uuid4()
        args = (world.project, TERMINAL, UUID(str(view["id"])), request, int(str(view["revision"])))
        first = await world.service.advance(*args, None)
        assert await world.service.advance(*args, None) == first
        assert world.calls == [FIRST]

    run(work)


@pytest.mark.parametrize("ordinal", [FIRST, NOTES])
def test_a_revocation_between_the_check_and_the_dispatch_wins(
    world: SkillWorld, ordinal: int
) -> None:
    async def work() -> None:
        await world.start()
        while (
            states(await world.view())[ordinal] != "pending"
            or world.calls
            != [
                FIRST,
                SECOND,
            ][:ordinal]
        ):
            await world.advance()
        ran = list(world.calls)
        service, store = world.service, world.store
        world.process()
        store.before["transition_step"] = lambda: asyncio.run(world.revoke())
        revision = int(str((await world.view())["revision"]))
        view = await service.advance(
            world.project, TERMINAL, UUID(str(world.run["id"])), uuid4(), revision, None
        )
        assert world.calls == ran and view["code"] == "SKILL_VERSION_REVOKED"
        assert view["state"] in {"blocked", "partial"}
        assert states(view)[ordinal] == "blocked"

    run(work)


@pytest.mark.parametrize("fault", [ValueError("synthetic"), OSError("synthetic")])
def test_an_unexpected_native_fault_settles_the_step(world: SkillWorld, fault: Exception) -> None:
    async def work() -> None:
        await world.start()
        world.native.on[FIRST] = raising(fault)
        view = await world.advance()
        assert states(view)[FIRST] == "unavailable" and codes(view)[FIRST] == "SKILL_STEP_FAULT"
        done = await world.finish()
        assert done["state"] == "partial" and world.calls == [FIRST, SECOND]

    run(work)


def test_faults_while_reading_a_reference_or_a_link_settle_the_step(world: SkillWorld) -> None:
    async def work() -> None:
        await world.start()
        world.quarantine.read = raising(OSError("synthetic"))  # type: ignore[method-assign]
        world.links.on = raising(RuntimeError("synthetic"))
        done = await world.finish()
        assert states(done) == ["satisfied", "satisfied", "unavailable", "unavailable"]
        assert codes(done)[NOTES] == codes(done)[CHECK] == "SKILL_STEP_FAULT"
        assert done["verification"] == "unavailable"

    # The instructions were read when the run was created; only the reference read fails.
    run(work)


def test_a_cancelled_request_does_not_leave_the_step_in_flight(world: SkillWorld) -> None:
    async def work() -> None:
        await world.start()
        entered, leave = threading.Event(), threading.Event()

        def hold() -> None:
            entered.set()
            leave.wait(5)

        world.native.on[FIRST] = hold
        task = asyncio.create_task(world.advance())
        await asyncio.to_thread(entered.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        leave.set()
        view = await world.view()
        assert states(view)[FIRST] == "unavailable"
        assert codes(view)[FIRST] == "SKILL_STEP_INTERRUPTED"
        assert (await world.finish())["state"] == "partial"
        assert world.calls == [FIRST, SECOND]

    run(work)


@pytest.mark.parametrize("place", ["before", "after", "native", "settle"])
def test_a_crash_never_runs_a_step_twice_or_strands_the_run(world: SkillWorld, place: str) -> None:
    async def work() -> None:
        await world.start()
        die = raising(Crash())
        if place == "native":
            world.native.on[FIRST] = die
        elif place == "settle":
            world.native.on[FIRST] = lambda: world.store.before.update({"transition_step": die})
        else:
            getattr(world.store, place)["transition_step"] = die
        with pytest.raises(Crash):
            await world.advance()
        ran = list(world.calls)
        world.process()
        if place != "before":
            with pytest.raises(ExternalError) as busy:
                await world.advance()
            assert busy.value.code == "SKILL_STEP_IN_FLIGHT"
            world.clock.advance(GRACE)
            # A read is enough: nobody has to know the run needs an advance.
            view = await world.view()
            assert states(view)[FIRST] == "unavailable" and view["state"] == "ready"
            assert codes(view)[FIRST] == "SKILL_STEP_OUTCOME_UNKNOWN"
            assert world.calls == ran
        done = await world.finish()
        assert done["state"] in TERMINAL_RUN_STATES
        assert set(states(done)) <= SETTLED_STEPS
        assert world.calls.count(FIRST) <= 1 and world.calls.count(SECOND) == 1

    run(work)


def test_a_cancel_during_a_step_keeps_its_settlement_and_admits_nothing(world: SkillWorld) -> None:
    async def work() -> None:
        await world.start()
        entered, leave = threading.Event(), threading.Event()

        def hold() -> None:
            entered.set()
            leave.wait(5)

        world.native.on[FIRST] = hold
        task = asyncio.create_task(world.advance())
        await asyncio.to_thread(entered.wait, 5)
        cancelled = await world.cancel()
        assert cancelled["state"] == "cancelled" and cancelled["in_flight"] == [FIRST]
        leave.set()
        view = await task
        assert view["state"] == "cancelled"
        assert states(view) == ["satisfied", "cancelled", "cancelled", "cancelled"]
        assert await world.view() == view and world.calls == [FIRST]

    run(work)


def test_a_cancel_racing_an_admission_is_whole(world: SkillWorld) -> None:
    async def work() -> None:
        await world.start()
        service, store = world.service, world.store
        world.process()
        store.before["transition_step"] = lambda: asyncio.run(world.cancel())
        revision = int(str((await world.view())["revision"]))
        with pytest.raises(ExternalError) as lost:
            await service.advance(
                world.project, TERMINAL, UUID(str(world.run["id"])), uuid4(), revision, None
            )
        assert lost.value.kind == "revision_conflict" and world.calls == []
        view = await world.view()
        assert view["state"] == "cancelled" and set(states(view)) == {"cancelled"}

    run(work)


def test_a_cancel_overtaken_by_an_admission_still_completes(world: SkillWorld) -> None:
    async def work() -> None:
        view = await world.start()
        service, store = world.service, world.store
        world.process()
        # The other worker settles a whole step after this cancel has read the steps.
        store.before["close_run"] = lambda: asyncio.run(world.advance())
        cancelled = await service.cancel(
            world.project, TERMINAL, UUID(str(view["id"])), uuid4(), int(str(view["revision"]))
        )
        assert cancelled["state"] == "cancelled"
        assert states(cancelled) == ["satisfied", "cancelled", "cancelled", "cancelled"]
        assert await world.view() == {k: v for k, v in cancelled.items() if k != "in_flight"}

    run(work)


@pytest.mark.parametrize("place", ["before", "after"])
def test_a_crash_while_cancelling_leaves_all_or_nothing(world: SkillWorld, place: str) -> None:
    async def work() -> None:
        await world.start()
        for name in ("transition_step", "update_run", "close_run"):
            getattr(world.store, place)[name] = raising(Crash())
        with pytest.raises(Crash):
            await world.cancel()
        world.process()
        view = await world.view()
        if view["state"] in TERMINAL_RUN_STATES:
            assert set(states(view)) == {"cancelled"} and view["result"] is not None
        else:
            assert set(states(view)) == {"pending"}

    run(work)


def test_a_dead_step_of_a_cancelled_run_is_settled_on_read(world: SkillWorld) -> None:
    async def work() -> None:
        await world.start()
        world.native.on[FIRST] = raising(Crash())
        with pytest.raises(Crash):
            await world.advance()
        world.process()
        assert (await world.cancel())["in_flight"] == [FIRST]
        world.clock.advance(GRACE)
        view = await world.view()
        assert view["state"] == "cancelled"
        assert states(view) == ["unavailable", "cancelled", "cancelled", "cancelled"]

    run(work)
