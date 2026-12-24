import asyncio
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from buildlens.api.main import create_app
from buildlens.application.outbound_gate import CanonicalOutbound, GateTicket, ProviderResult
from buildlens.core.config import Settings
from buildlens.domain.semantic_generation import ProviderConfig
from buildlens.infrastructure.planning_runtime import planning_runtime
from tests.legacy_schema import seed_legacy_schema
from tests.semantic_support import CatalogStack

pytestmark = pytest.mark.integration


def test_request_driven_investigation_retains_conditional_witness_and_report(
    pg_engine: Engine, tmp_path: Path
) -> None:
    (tmp_path / "service.py").write_text(
        "def reserve(owner):\n    return owner\ndef handler():\n    return reserve()\n"
    )
    stack = CatalogStack(pg_engine, tmp_path)
    snapshot = stack.prepared()
    settings = Settings(database_url=pg_engine.url.render_as_string(hide_password=False))
    root = f"/api/v1/projects/{stack.project.id}/investigations"
    with TestClient(create_app(settings)) as client:
        request = {
            "intent": {
                "snapshot_id": str(snapshot.id),
                "question": "Why does handler fail to reserve ownership?",
                "locators": ["service.py"],
            },
            "request_id": str(uuid4()),
        }
        created = client.post(root, json=request)
        assert created.status_code == 200, created.text
        state = created.json()
        assert client.post(root, json=request).json() == state
        path = f"{root}/{state['id']}"
        assert client.get(path.replace(str(stack.project.id), str(uuid4()))).status_code == 404
        for _ in range(8):
            if state["status"] != "running":
                break
            response = client.post(
                path + "/slice",
                json={"expected_checkpoint": state["checkpoint"], "request_id": str(uuid4())},
            )
            assert response.status_code == 200, response.text
            state = response.json()
        assert state["status"] == "completed", state
        assert state["usage"]["native_attempts"] <= 12
        assert state["evidence"]
        assert any(
            card["mechanical"][0]["proposition"]["predicate"] == "caller_omission"
            for card in state["hypotheses"]
        )
        report = client.get(path + "/report").json()
        assert report["integrity"] == "intact", report
        assert report["report"]["runtime_verification"] == "unavailable"
        assert (
            client.get(path).json()["report"]["integrity_digest"]
            == report["report"]["integrity_digest"]
        )
        assert client.get(path).headers["Cache-Control"] == "no-store"
        assert len(client.get(path + "/events").json()) > 3


@pytest.mark.parametrize("controller", ["agenda", "react"])
def test_exact_model_admission_is_single_use_and_model_cannot_promote_assessment(
    pg_engine: Engine, tmp_path: Path, controller: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "service.py").write_text(
        "def reserve(owner):\n    return owner\ndef handler():\n    return reserve()\n"
    )
    stack = CatalogStack(pg_engine, tmp_path)
    snapshot = stack.prepared()
    settings = Settings(database_url=pg_engine.url.render_as_string(hide_password=False))
    sent: list[str] = []

    class Provider:
        config = ProviderConfig(
            "local", "fixture", {}, "fixture.v1", {}, base_url="http://127.0.0.1:19999"
        )

        def status(self) -> dict[str, object]:
            return {"available": True}

        def render(
            self, instructions: str, data: str, schema: dict[str, object], max_output_tokens: int
        ) -> CanonicalOutbound:
            return CanonicalOutbound(
                "local",
                "fixture",
                {"instructions": instructions, "data": data, "schema": schema},
                {"max_output_tokens": max_output_tokens},
            )

        async def send(
            self, canonical: CanonicalOutbound, ticket: GateTicket, timeout_seconds: float
        ) -> ProviderResult:
            ticket.redeem(canonical)
            sent.append(canonical.digest)
            return ProviderResult(
                (
                    '{"hypotheses":[{"prediction":"Runtime binding might differ'
                    '","refuter_or_gap":"Observe actual binding","interpretatio'
                    'n":"Unresolved alternative","premises":[],"counterevidence'
                    '":[],"alternatives":["configuration"]}],"probes":[]}'
                ),
                "completed",
                "fixture",
                100,
                80,
            )

        async def close(self) -> None:
            pass

    root = f"/api/v1/projects/{stack.project.id}/investigations"
    with TestClient(create_app(settings)) as client:
        runtime = planning_runtime(client.app.state)
        runtime.investigator.generator = Provider
        state = client.post(
            root,
            json={
                "intent": {
                    "snapshot_id": str(snapshot.id),
                    "question": "Why does handler fail?",
                    "locators": ["service.py"],
                    "profile": "standard",
                    "model_opt_in": True,
                    "controller": controller,
                }
            },
        ).json()
        path = root + "/" + state["id"]
        state = client.post(
            path + "/slice",
            json={"expected_checkpoint": state["checkpoint"], "request_id": str(uuid4())},
        ).json()
        assert state["status"] == "awaiting_approval", state
        preview = client.get(path + "/preview")
        assert preview.status_code == 200, preview.text
        assert sent == []
        invalid = client.post(
            path + "/approve",
            json={
                "expected_checkpoint": state["checkpoint"],
                "request_id": str(uuid4()),
                "digest": "0" * 64,
            },
        )
        assert invalid.status_code == 409 and sent == []
        assert client.get(path).json()["checkpoint"] == state["checkpoint"]
        payload = {
            "expected_checkpoint": state["checkpoint"],
            "request_id": str(uuid4()),
            "digest": preview.json()["digest"],
        }
        approved = client.post(path + "/approve", json=payload)
        assert approved.status_code == 200, approved.text
        assert len(sent) == 1
        assert client.post(path + "/approve", json=payload).status_code == 200
        assert len(sent) == 1
        model = [
            card
            for card in approved.json()["hypotheses"]
            if card["interpretation"]["attributed_to"] == "model"
        ]
        assert model and model[0]["mechanical"] == []
        assert model[0]["interpretation"]["status"] == "unresolved"
        events = client.get(path + "/events").json()
        admissions = [item for item in events if item["command"] == "send_admission"]
        assert len(admissions) == 1 and admissions[0]["approval_consumed"]
        assert approved.json()["usage"]["model_attempts"] == 1
        from typing import Any

        from buildlens.application.tools import ToolError

        second = client.post(root, json={"intent": client.get(path).json()["intent"]}).json()
        second_path = root + "/" + second["id"]
        second = client.post(
            second_path + "/slice",
            json={"expected_checkpoint": second["checkpoint"], "request_id": str(uuid4())},
        ).json()
        exact = client.get(second_path + "/preview").json()
        original_commit = runtime.investigator.store.commit

        def fail_publication(*args: Any, **kwargs: Any) -> Any:
            if len(args) > 3 and args[3] == "provider_outcome":
                raise ToolError("INJECTED_AFTER_TRANSPORT_BEFORE_CHECKPOINT", "conflict")
            return original_commit(*args, **kwargs)

        failed_request = {
            "expected_checkpoint": second["checkpoint"],
            "request_id": str(uuid4()),
            "digest": exact["digest"],
        }
        with monkeypatch.context() as patch:
            patch.setattr(runtime.investigator.store, "commit", fail_publication)
            interrupted = client.post(second_path + "/approve", json=failed_request)
        assert interrupted.status_code == 409 and len(sent) == 2
        durable = client.get(second_path).json()
        assert durable["pending"]["consumed"]
        assert not any(
            card["interpretation"]["attributed_to"] == "model" for card in durable["hypotheses"]
        )
        recovered = client.post(
            second_path + "/slice",
            json={"expected_checkpoint": durable["checkpoint"], "request_id": str(uuid4())},
        )
        assert recovered.status_code == 200, recovered.text
        assert len(sent) == 2
        assert client.post(second_path + "/approve", json=failed_request).status_code == 200
        assert len(sent) == 2


def test_cancellation_fences_late_findings_and_recovery_charges_reserved_work(
    pg_engine: Engine, tmp_path: Path
) -> None:
    from buildlens.application.investigation_agenda import Agenda
    from buildlens.application.tools import ToolError
    from buildlens.domain.investigation import Intent
    from buildlens.infrastructure.runtime import LocalRuntime

    (tmp_path / "service.py").write_text("def reserve(owner):\n    return owner\n")
    stack = CatalogStack(pg_engine, tmp_path)
    snapshot = stack.prepared()
    runtime = LocalRuntime(
        Settings(database_url=pg_engine.url.render_as_string(hide_password=False))
    )
    try:
        service = planning_runtime(runtime).investigator
        state = service.create(
            stack.project.id,
            Intent(
                question="Inspect reserve ownership",
                snapshot_id=snapshot.id,
                locators=["service.py"],
            ),
            uuid4(),
        )
        claimed, _ = service.store.claim(state.project, state.id, state.checkpoint, uuid4())
        claimed.outstanding = {"native_attempts": 1, "rows": 100, "active_ms": 1000}
        reserved = service.store.commit(
            claimed, claimed.checkpoint, uuid4(), "fault_before_observation"
        )
        service.store.release(reserved.project, reserved.id, reserved.fence)
        recovered, _ = service.store.claim(
            reserved.project, reserved.id, reserved.checkpoint, uuid4()
        )
        assert recovered.usage["rows"] >= reserved.usage["rows"] + 100
        assert recovered.usage["native_attempts"] == 1
        cancelled = service.control(
            state.project, state.id, recovered.checkpoint, uuid4(), "cancel"
        )
        assert cancelled.status == "cancelled" and cancelled.report
        Agenda.finalize(recovered, "late_report")
        with pytest.raises(ToolError, match="INVESTIGATION_FENCE_LOST"):
            service.store.commit(recovered, recovered.checkpoint, uuid4(), "late_finding")
        assert (
            service.store.get(state.project, state.id).report.integrity_digest
            == cancelled.report.integrity_digest
        )
    finally:
        asyncio.run(runtime.close())


def test_replay_qualifies_missing_source_and_explicit_plan_handoff(
    pg_engine: Engine, tmp_path: Path
) -> None:
    source = tmp_path / "service.py"
    source.write_text(
        "def reserve(owner):\n    return owner\ndef handler():\n    return reserve()\n"
    )
    stack = CatalogStack(pg_engine, tmp_path)
    snapshot = stack.prepared()
    root = f"/api/v1/projects/{stack.project.id}/investigations"
    with TestClient(
        create_app(Settings(database_url=pg_engine.url.render_as_string(hide_password=False)))
    ) as client:
        state = client.post(
            root,
            json={
                "intent": {
                    "snapshot_id": str(snapshot.id),
                    "question": "Inspect handler failure",
                    "locators": ["service.py"],
                }
            },
        ).json()
        path = root + "/" + state["id"]
        for _ in range(8):
            if state["status"] != "running":
                break
            response = client.post(
                path + "/slice",
                json={"expected_checkpoint": state["checkpoint"], "request_id": str(uuid4())},
            )
            assert response.status_code == 200, response.text
            state = response.json()
        reference = next(item for item in state["evidence"] if item["tool"] == "read_file")
        replay = client.get(path + "/evidence/" + reference["id"])
        assert replay.json()["evidence_verification"] == "verified", replay.text
        handoff = client.post(
            path + "/handoff",
            json={
                "expected_checkpoint": state["checkpoint"],
                "request_id": str(uuid4()),
                "selected_findings": [state["hypotheses"][0]["id"]],
            },
        )
        assert handoff.status_code == 200, handoff.text
        assert any(item["tool"] == "investigation_import" for item in handoff.json()["analysis"])
        source.unlink()
        replay = client.get(path + "/evidence/" + reference["id"])
        assert replay.json()["evidence_availability"] == "captured_and_unreverified", replay.text
        assert replay.json()["dependent_findings"] == "qualified"


def test_row_ledger_stops_hidden_candidate_work_before_hydration(
    pg_engine: Engine, tmp_path: Path
) -> None:
    from threading import BoundedSemaphore
    from time import monotonic

    from buildlens.application.tools import Dispatcher, Observation, Scope, Tool, Work
    from buildlens.application.work_ledger import Ledger
    from buildlens.domain.investigation import profile
    from buildlens.domain.tools import ItemPage, PageArgs
    from buildlens.infrastructure.runtime import LocalRuntime

    (tmp_path / "service.py").write_text("value = 1\n")
    stack = CatalogStack(pg_engine, tmp_path)
    snapshot = stack.prepared()
    runtime = LocalRuntime(
        Settings(database_url=pg_engine.url.render_as_string(hide_password=False))
    )
    hydrated = False
    service = planning_runtime(runtime)

    def expensive(scope: Scope, args: PageArgs, work: Work) -> Observation:
        nonlocal hydrated
        with runtime.session_factory() as session:
            rows = session.execute(
                text("SELECT value FROM generate_series(1, 50000) AS value")
            ).all()
            hydrated = True
        return Observation(ItemPage(items=[{"value": rows[0][0]}]), {})

    try:
        dispatcher = Dispatcher(
            [
                Tool(
                    "candidate_probe",
                    "Bounded test producer",
                    "analysis",
                    PageArgs,
                    ItemPage,
                    expensive,
                )
            ],
            service.inventory.authority,
            service.inventory.retain,
            BoundedSemaphore(1),
            4096,
            audit=service.inventory.audit,
        )
        limits = profile("local").work_limits()
        limits["rows"] = 32
        ledger = Ledger(limits)
        result = dispatcher.invoke(
            Scope(stack.project.id, snapshot.id, "api"),
            "candidate_probe",
            {},
            Work(monotonic() + 5, ledger=ledger),
        )
        assert result.data is None and result.receipt.code == "WORK_LIMIT_ROWS"
        assert not hydrated and result.receipt.result_bytes == 0
        assert ledger.snapshot()["rows"] == 32
    finally:
        asyncio.run(runtime.close())


@pytest.mark.parametrize("pg_engine", ["0022_engineering_plans"], indirect=True)
def test_populated_0022_upgrade_preserves_receipts_and_revision_bytes(
    pg_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from alembic.config import Config
    from sqlalchemy import select

    from alembic import command
    from buildlens.application.tools import Scope
    from buildlens.domain.planning import Intent
    from buildlens.infrastructure.persistence.models import ToolReceiptRecord
    from buildlens.infrastructure.runtime import LocalRuntime

    (tmp_path / "service.py").write_text("def reserve(owner):\n    return owner\n")
    finish_seeding = seed_legacy_schema(pg_engine, monkeypatch)
    stack = CatalogStack(pg_engine, tmp_path)
    snapshot = stack.prepared()
    runtime = LocalRuntime(
        Settings(database_url=pg_engine.url.render_as_string(hide_password=False))
    )
    try:
        service = planning_runtime(runtime)
        # Reproduce legacy receipt-producing behavior on the populated 0022 schema.
        service.dispatcher._audit = None
        plan = service.planning.create(
            stack.project.id,
            Intent(
                snapshot_id=snapshot.id,
                objective="Inspect reserve ownership",
                locators=["service.py"],
            ),
            uuid4(),
        )
        from uuid import UUID

        plan_id = UUID(str(plan["id"]))
        service.planning.prepare(stack.project.id, plan_id)
        published = service.planning.publish(stack.project.id, plan_id)
        revision = UUID(str(published["revision"]["id"]))
        canonical = service.store.canonical_revision(stack.project.id, plan_id, revision)
        with runtime.session_factory() as session:
            before = {row.id: row.payload for row in session.scalars(select(ToolReceiptRecord))}
        config = Config(str(Path(__file__).parents[2] / "alembic.ini"))
        config.set_main_option("script_location", str(Path(__file__).parents[2] / "alembic"))
        finish_seeding()
        command.upgrade(config, "head")
        with runtime.session_factory() as session:
            assert {
                row.id: row.payload for row in session.scalars(select(ToolReceiptRecord))
            } == before
        assert service.store.canonical_revision(stack.project.id, plan_id, revision) == canonical
        for invocation, original in before.items():
            assert (
                service.inventory.receipt(
                    Scope(stack.project.id, snapshot.id, "api"), invocation
                ).model_dump(mode="json")
                == original
            )
        command.downgrade(config, "0022_engineering_plans")
        command.upgrade(config, "head")
        assert service.store.canonical_revision(stack.project.id, plan_id, revision) == canonical
    finally:
        asyncio.run(runtime.close())


def test_cancel_holds_physical_slot_until_owning_thread_returns(
    pg_engine: Engine, tmp_path: Path
) -> None:
    from dataclasses import replace
    from threading import Event, Thread

    from buildlens.application.tools import Observation, Scope, ToolError, Work
    from buildlens.domain.investigation import Intent
    from buildlens.domain.tools import ReadArgs
    from buildlens.infrastructure.runtime import LocalRuntime

    (tmp_path / "service.py").write_text("def reserve(owner):\n    return owner\n")
    stack = CatalogStack(pg_engine, tmp_path)
    snapshot = stack.prepared()
    runtime = LocalRuntime(
        Settings(database_url=pg_engine.url.render_as_string(hide_password=False))
    )
    service = planning_runtime(runtime)
    entered, release = Event(), Event()
    errors: list[str] = []
    tool = service.dispatcher._tools["read_file"]

    def blocked(scope: Scope, args: ReadArgs, work: Work) -> Observation:
        entered.set()
        assert release.wait(10)
        return tool.execute(scope, args, work)

    service.dispatcher._tools["read_file"] = replace(tool, handler=blocked)
    state = service.investigator.create(
        stack.project.id,
        Intent(question="Inspect ownership", snapshot_id=snapshot.id, locators=["service.py"]),
        uuid4(),
    )

    def execute() -> None:
        try:
            service.investigator.slice(state.project, state.id, state.checkpoint, uuid4())
        except ToolError as error:
            errors.append(error.code)

    thread = Thread(target=execute)
    try:
        thread.start()
        assert entered.wait(5)
        current = service.investigator.store.get(state.project, state.id)
        cancelled = service.investigator.control(
            state.project, state.id, current.checkpoint, uuid4(), "cancel"
        )
        assert thread.is_alive() and state.project in service.investigator._active
        with pytest.raises(ToolError, match="INVESTIGATION_WORKER_BUSY"):
            service.investigator.slice(state.project, state.id, cancelled.checkpoint, uuid4())
        release.set()
        thread.join(5)
        assert not thread.is_alive()
        assert state.project not in service.investigator._active
        assert service.investigator.store.get(state.project, state.id).evidence == []
        assert errors
    finally:
        release.set()
        thread.join(5)
        asyncio.run(runtime.close())


def test_control_of_inactive_run_does_not_revoke_another_run_lease(
    pg_engine: Engine, tmp_path: Path
) -> None:
    from buildlens.domain.investigation import Intent
    from buildlens.infrastructure.runtime import LocalRuntime

    (tmp_path / "service.py").write_text("value = 1\n")
    stack = CatalogStack(pg_engine, tmp_path)
    snapshot = stack.prepared()
    runtime = LocalRuntime(
        Settings(database_url=pg_engine.url.render_as_string(hide_password=False))
    )
    try:
        service = planning_runtime(runtime).investigator
        intent = Intent(question="Inspect value", snapshot_id=snapshot.id)
        inactive = service.create(stack.project.id, intent, uuid4())
        active = service.create(stack.project.id, intent, uuid4())
        active, _ = service.store.claim(active.project, active.id, active.checkpoint, uuid4())
        service.control(inactive.project, inactive.id, inactive.checkpoint, uuid4(), "cancel")
        assert (
            service.store.commit(active, active.checkpoint, uuid4(), "still_authorized").fence
            == active.fence
        )
    finally:
        asyncio.run(runtime.close())
