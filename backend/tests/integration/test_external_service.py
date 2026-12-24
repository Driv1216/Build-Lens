"""Service invariants for governed external actions: at most one send per approval, no send
after revocation, unknown delivery never retried, and a legal state after every crash."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError

from buildlens.application.external_ports import CheckResult, TransportFailure, WireResponse
from buildlens.domain.external import ExternalError
from tests.external_support import BROWSER, TERMINAL, Crash, World

pytestmark = pytest.mark.integration
HORIZON = 61


@pytest.fixture
def world(pg_engine: Engine) -> World:
    return World(pg_engine)


def raising(error: BaseException) -> Callable[..., Any]:
    def fault(*_: object) -> Any:
        raise error

    return fault


def run(work: Callable[[], Awaitable[None]]) -> None:
    asyncio.run(work())  # type: ignore[arg-type]


def test_concurrent_approvals_of_one_preview_send_once(world: World) -> None:
    async def work() -> None:
        await world.connect()
        preview = await world.preview()
        request = uuid4()
        results = await asyncio.gather(
            *(world.approve(preview) for _ in range(4)),
            world.approve(preview, request),
            world.approve(preview, request),
            return_exceptions=True,
        )
        assert sum(isinstance(r, dict) and r["state"] == "succeeded" for r in results) == 1
        assert all(isinstance(r, dict | ExternalError) for r in results)
        assert world.mutations == 1
        assert len(await world.attempts()) == 1

    run(work)


def test_two_previews_of_one_target_in_two_processes_send_once(world: World) -> None:
    async def work() -> None:
        await world.connect()
        first, second = await world.preview(), await world.preview()
        gate = asyncio.Event()

        async def held() -> None:
            await gate.wait()

        world.sender.on["/comment"] = held
        one = asyncio.create_task(world.approve(first))
        while not world.mutations:
            await asyncio.sleep(0.01)
        world.process()
        with pytest.raises(ExternalError) as busy:
            await world.approve(second)
        assert busy.value.kind == "duplicate_intent"
        gate.set()
        assert (await one)["state"] == "succeeded" and world.mutations == 1

    run(work)


def test_a_repeated_request_returns_the_first_result_without_a_second_send(world: World) -> None:
    async def work() -> None:
        await world.connect()
        preview, request = await world.preview(), uuid4()
        first = await world.approve(preview, request)
        assert await world.approve(preview, request) == first and world.mutations == 1

    run(work)


def test_revocation_by_another_process_wins_the_dispatch_race(world: World) -> None:
    async def work() -> None:
        await world.connect()
        preview = await world.preview()
        service, store = world.service, world.store
        other = world.process()

        def revoke_first() -> None:
            asyncio.run(world.revoke(other))

        store.before["begin_dispatch"] = revoke_first
        result = await service.approve(
            world.project, BROWSER, UUID(str(preview["id"])), str(preview["digest"]), uuid4()
        )
        assert result["state"] == "denied" and result["code"] == "EXTERNAL_GRANT_CHANGED"
        assert world.mutations == 0

    run(work)


def test_revoked_connections_refuse_open_previews_and_new_ones(world: World) -> None:
    async def work() -> None:
        await world.connect()
        preview = await world.preview()
        await world.revoke()
        for process in (world.service, world.process()):
            del process
            with pytest.raises(ExternalError):
                await world.approve(preview)
            with pytest.raises(ExternalError):
                await world.preview()
        assert world.sent == []

    run(work)


def test_revocation_is_durable_when_the_secret_store_fails(world: World) -> None:
    async def work() -> None:
        await world.connect()
        delete = world.secrets.delete
        world.secrets.delete = raising(  # type: ignore[method-assign]
            ExternalError("unavailable", "EXTERNAL_KEYCHAIN_LOCKED")
        )
        revoked = await world.revoke()
        assert revoked["connection"]["status"] == "revoked"
        assert revoked["local_credentials"] == ["failed"]
        world.secrets.delete = delete  # type: ignore[method-assign]
        # Asking again finishes the cleanup, although the revision has moved on.
        assert (await world.revoke())["local_credentials"] == ["deleted"]
        assert (await world.revoke())["local_credentials"] == ["absent"]

    run(work)


@pytest.mark.parametrize(
    ("place", "sends", "state"),
    [
        ("after:admit", 0, "cancelled_before_send"),
        ("before:begin_dispatch", 0, "cancelled_before_send"),
        ("after:begin_dispatch", 0, "delivery_unknown"),
        ("send", 1, "delivery_unknown"),
        ("before:settle", 1, "delivery_unknown"),
        ("after:settle", 1, "succeeded"),
        ("postcondition", 1, "succeeded"),
        ("before:store_response", 1, "succeeded"),
    ],
)
def test_every_crash_point_ends_in_a_legal_state(
    world: World, place: str, sends: int, state: str
) -> None:
    async def work() -> None:
        await world.connect()
        preview = await world.preview()
        crash = raising(Crash())
        when, _, name = place.partition(":")
        if place == "send":
            world.sender.on["/comment"] = crash
        elif place == "postcondition":
            world.adapter.postcheck = lambda _: CheckResult(True, "SEEN")
            world.sender.on["/post"] = crash
        else:
            getattr(world.store, when)[name] = crash
        with pytest.raises(Crash):
            await world.approve(preview)
        assert world.mutations == sends

        world.process()
        world.clock.advance(HORIZON)
        (attempt,) = await world.attempts()
        assert attempt["state"] == state
        assert attempt["unresolved"] is (state == "delivery_unknown")
        with pytest.raises(ExternalError):
            await world.approve(preview)
        assert world.mutations == sends
        if state == "delivery_unknown":
            with pytest.raises(ExternalError, match="UNRESOLVED"):
                await world.approve(await world.preview())
            done = await world.service.reconcile(
                world.project,
                BROWSER,
                UUID(str(attempt["id"])),
                int(str(attempt["revision"])),
                uuid4(),
            )
            assert done["reconciliation"]["outcome"] == "confirmed_delivered"
            assert world.mutations == sends
        assert (await world.approve(await world.preview()))["state"] == "succeeded"

    run(work)


def test_the_first_reconcile_after_a_crash_succeeds(world: World) -> None:
    async def work() -> None:
        await world.connect()
        preview = await world.preview()
        world.sender.on["/comment"] = raising(Crash())
        with pytest.raises(Crash):
            await world.approve(preview)
        # The operator saw this revision before the process died.
        seen = world.store.list_attempts(world.project, None, 5).items[0]
        assert seen["state"] == "dispatching"
        world.process()
        with pytest.raises(ExternalError, match="STILL_RUNNING"):
            await reconcile(seen)
        world.clock.advance(HORIZON)
        done = await reconcile(seen)
        assert done["reconciliation"]["outcome"] == "confirmed_delivered"

    async def reconcile(seen: Any) -> Any:
        return await world.service.reconcile(
            world.project, BROWSER, UUID(seen["id"]), seen["revision"], uuid4()
        )

    run(work)


def test_a_crashed_attempt_does_not_block_the_next_approval(world: World) -> None:
    async def work() -> None:
        await world.connect()
        world.store.after["admit"] = raising(Crash())
        with pytest.raises(Crash):
            await world.approve(await world.preview())
        world.process()
        world.clock.advance(HORIZON)
        assert (await world.approve(await world.preview()))["state"] == "succeeded"

    run(work)


@pytest.mark.parametrize(
    "fault",
    [
        TransportFailure("after_send", "RESPONSE_INTERRUPTED"),
        RuntimeError("socket"),
        TimeoutError(),
        ExternalError("denial", "LATE"),
    ],
)
def test_unknown_delivery_is_recorded_once_and_never_retried(world: World, fault: Any) -> None:
    async def work() -> None:
        await world.connect()
        preview = await world.preview()
        world.sender.on["/comment"] = raising(fault)
        try:
            await world.approve(preview)
        except ExternalError as error:
            assert error.kind == "delivery_unknown" and error.attempt
        (attempt,) = await world.attempts()
        assert attempt["state"] == "delivery_unknown" and attempt["reconciliation"] == "pending"
        for _ in range(2):
            with pytest.raises(ExternalError):
                await world.approve(preview)
        with pytest.raises(ExternalError, match="UNRESOLVED"):
            await world.approve(await world.preview())
        assert world.mutations == 1

    run(work)


def test_a_failure_before_send_frees_the_target(world: World) -> None:
    async def work() -> None:
        await world.connect()
        world.sender.on["/comment"] = raising(TransportFailure("before_send", "DNS_REFUSED"))
        assert (await world.approve(await world.preview()))["state"] == "cancelled_before_send"
        world.sender.on.clear()
        assert (await world.approve(await world.preview()))["state"] == "succeeded"

    run(work)


def test_a_storage_fault_before_the_send_is_not_reported_as_unknown(world: World) -> None:
    async def work() -> None:
        await world.connect()
        world.store.before["begin_dispatch"] = raising(OperationalError("x", {}, Exception()))
        result = await world.approve(await world.preview())
        assert result["state"] == "cancelled_before_send" and world.mutations == 0

    run(work)


@pytest.mark.parametrize("fault", [ValueError("shape"), KeyError("x"), AttributeError("y")])
def test_a_precondition_that_cannot_be_read_stops_the_send(world: World, fault: Any) -> None:
    async def work() -> None:
        await world.connect()

        def check(_: WireResponse) -> CheckResult:
            raise fault

        world.adapter.precheck = check
        assert (await world.approve(await world.preview()))["state"] == "cancelled_before_send"
        assert world.mutations == 0

    run(work)


def test_an_uninterpretable_response_leaves_delivery_unknown(world: World) -> None:
    async def work() -> None:
        await world.connect()
        world.adapter.interpret = raising(KeyError("missing"))
        assert (await world.approve(await world.preview()))["state"] == "delivery_unknown"
        world.adapter.interpret = lambda response: response.nothing  # type: ignore[attr-defined]
        second = await world.approve(await world.preview("OCTO-2"))
        assert second["state"] == "delivery_unknown" and second["reconciliation"] == "pending"

    run(work)


@pytest.mark.parametrize(
    "fault", [RuntimeError("late"), TransportFailure("after_send", "X"), ValueError("bad")]
)
def test_a_known_success_survives_a_failed_postcondition(world: World, fault: Any) -> None:
    async def work() -> None:
        await world.connect()
        world.adapter.postcheck = lambda _: CheckResult(True, "SEEN")
        world.sender.on["/post"] = raising(fault)
        result = await world.approve(await world.preview())
        assert result["state"] == "succeeded" and result["remote_ids"] == {"comment": "77"}
        assert result["observed"]["postcondition"] == "POSTCONDITION_UNAVAILABLE"

    run(work)


def test_the_effect_is_durable_before_the_postcondition_is_read(world: World) -> None:
    async def work() -> None:
        await world.connect()
        seen: list[Any] = []

        def look() -> None:
            seen.append(world.store.list_attempts(world.project, None, 5).items[0]["state"])

        world.adapter.postcheck = lambda _: CheckResult(True, "SEEN", {"length": 5})
        world.sender.on["/post"] = look
        result = await world.approve(await world.preview())
        assert seen == ["succeeded"]
        assert result["observed"] == {"postcondition": "SEEN", "length": 5}
        (stored,) = await world.attempts()
        assert stored["observed"] == result["observed"]

    run(work)


def test_cancelling_the_caller_leaves_a_recorded_outcome(world: World) -> None:
    async def work() -> None:
        await world.connect()
        world.sender.on["/comment"] = lambda: asyncio.sleep(30)
        task = asyncio.create_task(world.approve(await world.preview()))
        while not world.mutations:
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        (attempt,) = await world.attempts()
        assert attempt["state"] == "delivery_unknown"

    run(work)


def test_recovery_by_a_second_process_fences_the_slow_first_one(world: World) -> None:
    async def work() -> None:
        await world.connect()
        preview = await world.preview()
        first, store = world.service, world.store
        world.process()

        def recover_elsewhere() -> None:
            world.clock.advance(HORIZON)
            asyncio.run(world.service.recover(world.project))

        store.before["begin_dispatch"] = recover_elsewhere
        result = await first.approve(
            world.project, BROWSER, UUID(str(preview["id"])), str(preview["digest"]), uuid4()
        )
        assert result["state"] == "cancelled_before_send" and world.mutations == 0

    run(work)


def test_a_late_receipt_is_kept_without_resolving_the_attempt(world: World) -> None:
    async def work() -> None:
        await world.connect()
        preview = await world.preview()
        first, store = world.service, world.store
        world.process()

        def recover_elsewhere() -> None:
            world.clock.advance(HORIZON)
            asyncio.run(world.service.recover(world.project))

        store.before["settle"] = recover_elsewhere
        result = await first.approve(
            world.project, BROWSER, UUID(str(preview["id"])), str(preview["digest"]), uuid4()
        )
        assert result["state"] == "delivery_unknown" and result["unresolved"]
        assert result["observed"]["late_receipt"]["state"] == "succeeded"
        assert world.mutations == 1

    run(work)


def test_reads_settle_without_pending_reconciliation(world: World) -> None:
    async def work() -> None:
        await world.connect()
        done = await world.approve(await world.preview(operation="jira.fetch"))
        assert done["state"] == "succeeded" and done["read"]
        for fault in (RuntimeError("x"), TimeoutError(), TransportFailure("after_send", "X")):
            world.sender.on["/fetch"] = raising(fault)
            lost = await world.approve(await world.preview(operation="jira.fetch"))
            assert lost["state"] == "delivery_unknown" and not lost["unresolved"]
        world.sender.on["/fetch"] = raising(Crash())
        with pytest.raises(Crash):
            await world.approve(await world.preview(operation="jira.fetch"))
        world.process()
        world.clock.advance(HORIZON)
        assert not any(row["unresolved"] for row in await world.attempts())

    run(work)


def test_reconcile_races_record_one_resolution(world: World) -> None:
    async def work() -> None:
        await world.connect()
        world.sender.on["/comment"] = raising(TransportFailure("after_send", "X"))
        await world.approve(await world.preview())
        (attempt,) = await world.attempts()
        results = await asyncio.gather(
            *(
                world.service.reconcile(
                    world.project,
                    BROWSER,
                    UUID(str(attempt["id"])),
                    int(str(attempt["revision"])),
                    uuid4(),
                )
                for _ in range(2)
            ),
            return_exceptions=True,
        )
        assert sum(isinstance(r, dict) for r in results) == 1
        assert world.mutations == 1

    run(work)


def test_an_unavailable_audit_store_stops_dispatch(world: World) -> None:
    async def work() -> None:
        await world.connect()
        preview = await world.preview()
        world.store.before["admit"] = raising(OperationalError("x", {}, Exception()))
        with pytest.raises(ExternalError) as error:
            await world.approve(preview)
        assert error.value.kind == "audit_unavailable" and world.sent == []
        # Nothing was consumed, so the same preview can still be approved.
        assert (await world.approve(preview))["state"] == "succeeded"

    run(work)


def test_terminal_actions_refuse_a_browser(world: World) -> None:
    async def work() -> None:
        connection = await world.connect()
        with pytest.raises(ExternalError, match="TERMINAL"):
            await world.service.begin_oauth(world.project, BROWSER, UUID(str(connection["id"])), 2)
        assert TERMINAL.terminal and world.sent == []

    run(work)
