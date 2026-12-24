import asyncio
import subprocess
from hashlib import sha256
from pathlib import Path
from time import monotonic, time
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, update

from buildlens.api.main import create_app
from buildlens.application.plan_state import PlanState
from buildlens.application.tools import Scope, ToolError, Work
from buildlens.core.config import Settings
from buildlens.domain.planning import Intent, Requirement
from buildlens.infrastructure.persistence.models import EngineeringRevisionRecord, ToolReceiptRecord
from buildlens.infrastructure.planning_runtime import planning_runtime
from buildlens.infrastructure.runtime import LocalRuntime
from tests.flow_support import FLOW_REPOSITORY, FlowStack
from tests.legacy_schema import seed_legacy_schema
from tests.semantic_support import CatalogStack

pytestmark = pytest.mark.integration


def test_http_plan_reopens_native_hypothesis_and_honors_scope(
    pg_engine: Engine, tmp_path: Path
) -> None:
    source = tmp_path / "cases.py"
    source.write_text("def f(count=1):\n    return count\n\ndef caller():\n    return f()\n")
    stack = CatalogStack(pg_engine, tmp_path)
    snapshot = stack.prepared()
    settings = Settings(database_url=pg_engine.url.render_as_string(hide_password=False))
    base = f"/api/v1/projects/{stack.project.id}"
    tools = f"{base}/snapshots/{snapshot.id}/tools"
    with TestClient(create_app(settings)) as client:
        assert len(client.get(tools).json()) == 12
        hold = client.post(f"{tools}/invoke", json={"tool": "run_test"})
        assert hold.json()["receipt"]["code"] == "ISOLATED_EXECUTION_UNAVAILABLE"
        assert hold.json()["receipt"]["attempt_id"] is None
        result = client.post(
            f"{tools}/invoke",
            json={
                "tool": "read_file",
                "arguments": {"locator": "cases.py"},
            },
        )
        assert result.json()["data"]["text"] == source.read_text()
        assert result.headers["Cache-Control"] == "no-store"
        attempted_escape = client.post(
            f"{tools}/invoke",
            json={
                "tool": "read_file",
                "arguments": {"locator": "../case.py"},
            },
        )
        assert attempted_escape.json()["receipt"]["outcome"] == "denied"
        assert client.get(tools.replace(str(stack.project.id), str(uuid4()))).status_code == 404
        create = client.post(
            base + "/plans",
            json={
                "intent": {
                    "objective": "Require callers to supply a count",
                    "snapshot_id": str(snapshot.id),
                    "locators": ["cases.py"],
                }
            },
        )
        assert create.status_code == 200, create.text
        path = f"{base}/plans/{create.json()['id']}"
        prepared = client.post(f"{path}/prepare", json={})
        assert prepared.json()["status"] == "prepared", prepared.text
        draft = client.post(
            f"{path}/draft",
            json={
                "recommended": "require",
                "strategies": [
                    {
                        "id": "require",
                        "title": "Change the signature",
                        "rationale": "Explicit count",
                        "changes": [
                            {
                                "id": "count",
                                "family": "interface",
                                "target": "f",
                                "property": "signature",
                                "description": "Require count",
                                "locator": "cases.py",
                            }
                        ],
                    }
                ],
                "hypotheses": [
                    {
                        "strategy": "require",
                        "changes": ["count"],
                        "locator": "cases.py",
                        "operations": [
                            {"kind": "require_parameter", "target": "f", "member": "count"}
                        ],
                    }
                ],
            },
        )
        assert draft.status_code == 200, draft.text
        candidate = draft.json()["candidates"][0]
        confirmation = f"{path}/candidates/{candidate['id']}/confirm"
        denied = client.post(confirmation, json={"digest": "0" * 64, "prepare": True})
        assert denied.status_code == 409
        applied = client.post(confirmation, json={"digest": candidate["digest"], "prepare": True})
        assert applied.status_code == 200, applied.text
        assert applied.json()["candidates"][0]["status"] == "confirmed", applied.text
        assert any(
            item["property"] == "signature" and item["origin"] == "derived"
            for item in applied.json()["obligations"]
        )
        assert "count=1" in source.read_text()
        published = client.post(f"{path}/publish", json={})
        assert published.status_code == 200, published.text
        revision = published.json()["revision"]["id"]
        saved = client.get(f"{path}/revisions/{revision}")
        assert saved.json()["digest"] == published.json()["digest"]
        export = client.get(f"{path}/revisions/{revision}/export")
        assert sha256(export.content).hexdigest() == saved.json()["digest"]
        assert client.post(f"{path}/publish", json={}).json()["digest"] == saved.json()["digest"]
        receipt_id = UUID(prepared.json()["receipts"][0])
        with pg_engine.begin() as connection:
            record = ToolReceiptRecord
            receipt = connection.scalar(select(record.payload).where(record.id == receipt_id))
            receipt["gaps"].append("tampered")
            connection.execute(
                update(record).where(record.id == receipt_id).values(payload=receipt)
            )
        assert client.get(f"{path}/revisions/{revision}/verification").json()["detail"]["code"] == (
            "TOOL_RECEIPT_INTEGRITY_FAILED"
        )
        with pg_engine.begin() as connection:
            row = EngineeringRevisionRecord
            payload = connection.scalar(select(row.payload).where(row.id == UUID(revision)))
            payload["gaps"].append("tampered")
            connection.execute(update(row).where(row.id == UUID(revision)).values(payload=payload))
        assert client.get(f"{path}/revisions/{revision}").json()["detail"]["code"] == (
            "PLAN_REVISION_INTEGRITY_FAILED"
        )


def test_indexed_relationships_and_live_git(
    pg_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = tmp_path / "repository"
    main.mkdir()
    stack = FlowStack(pg_engine, main, FLOW_REPOSITORY)
    flow_run = stack.build()
    settings = Settings(database_url=pg_engine.url.render_as_string(hide_password=False))
    runtime = LocalRuntime(settings)

    def no_full_load(*args: object, **kwargs: object) -> None:
        raise AssertionError("Scoped tools attempted a whole-graph load")

    try:
        built = planning_runtime(runtime)
        scope = Scope(stack.project_id, stack.snapshot_id, "cli")
        monkeypatch.setattr(built.intelligence.architecture, "graph", no_full_load)
        monkeypatch.setattr(built.intelligence.traces, "trace", no_full_load)
        edge = next(item for item in stack.edges(flow_run) if item.target_key)
        flow = built.dispatcher.invoke(
            scope,
            "trace_flow",
            {"keys": [edge.source_key]},
            Work(monotonic() + 8),
        )
        assert flow.data and flow.data["relationships"]
        assert "RELATIONSHIPS_WITHOUT_EXECUTION_VERDICTS" in flow.receipt.gaps
        locators = [key for key in FLOW_REPOSITORY if key.endswith(".py")]
        architecture = built.dispatcher.invoke(
            scope,
            "query_architecture",
            {"keys": ["locator:" + locators[0]]},
            Work(monotonic() + 8),
        )
        assert architecture.data and architecture.data["nodes"]

        git = ["git", "-C", str(main)]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "add", "--", "."], check=True)
        subprocess.run(
            [
                *git,
                "-c",
                "user.email=test@example.test",
                "-c",
                "user.name=Test",
                "commit",
                "-qm",
                "baseline",
            ],
            check=True,
        )
        target = main / locators[0]
        with target.open("a") as output:
            output.write("\n# additional source\n")
        status = built.dispatcher.invoke(
            scope,
            "git_status",
            {},
            Work(monotonic() + 8),
        )
        assert status.data and status.data["items"]
        diff = built.dispatcher.invoke(
            scope,
            "git_diff",
            {"mode": "unstaged", "locator": locators[0]},
            Work(monotonic() + 8),
        )
        assert diff.data and "+# additional source" in diff.data["hunks"]
        assert "LIVE_GIT_ADVISORY" in diff.receipt.gaps
        for name in ("objects", "refs"):
            directory = main / ".git" / name
            backup = tmp_path / f"untouched-{name}"
            directory.rename(backup)
            directory.symlink_to(backup, target_is_directory=True)
            denied = built.dispatcher.invoke(scope, "git_status", {}, Work(monotonic() + 8))
            assert denied.receipt.code == "GIT_LAYOUT_UNSUPPORTED"
            directory.unlink()
            backup.rename(directory)
    finally:
        asyncio.run(runtime.close())


def test_preview_confirmation_single_use_and_independent_rounds(
    pg_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from buildlens.application.outbound_gate import CanonicalOutbound, GateTicket, ProviderResult
    from buildlens.domain.semantic_generation import ProviderConfig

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
                {
                    "instructions": instructions,
                    "data": data,
                    "schema": schema,
                },
                {"max_output_tokens": max_output_tokens},
            )

        async def send(
            self, canonical: CanonicalOutbound, ticket: GateTicket, timeout_seconds: float
        ) -> ProviderResult:
            ticket.redeem(canonical)
            sent.append(canonical.digest)
            return ProviderResult('{"strategies":[]}', "completed", "fixture")

        async def close(self) -> None:
            pass

    monkeypatch.setattr(
        "buildlens.infrastructure.planning_runtime.semantic_generator", lambda settings: Provider()
    )
    (tmp_path / "target.py").write_text("def run():\n    return 'public'\n")
    stack = CatalogStack(pg_engine, tmp_path)
    snapshot = stack.prepared()
    settings = Settings(
        database_url=pg_engine.url.render_as_string(hide_password=False),
        plan_generation_enabled=True,
    )
    base = f"/api/v1/projects/{stack.project.id}/plans"
    with TestClient(create_app(settings)) as client:
        started = client.post(
            base,
            json={
                "intent": {
                    "objective": "Preserve the return contract",
                    "snapshot_id": str(snapshot.id),
                }
            },
        )
        path = f"{base}/{started.json()['id']}"
        assert client.post(f"{path}/prepare", json={}).status_code == 200
        preview = client.post(f"{path}/preview", json={})
        assert preview.status_code == 200, preview.text
        assert sent == []
        first = preview.json()["digest"]
        assert client.get(path).json()["active"] is False
        assert client.post(f"{path}/generate", json={"digest": "0" * 64}).status_code == 409
        generated = client.post(f"{path}/generate", json={"digest": first})
        assert generated.status_code == 200, generated.text
        assert sent == [first]
        second_preview = client.post(f"{path}/preview", json={})
        assert second_preview.status_code == 200, second_preview.text
        second = second_preview.json()["digest"]
        assert first != second
        assert client.post(f"{path}/generate", json={"digest": first}).status_code == 409
        assert client.post(f"{path}/generate", json={"digest": second}).status_code == 200
        assert sent == [first, second]
        assert client.post(f"{path}/preview", json={}).status_code == 503


def test_gemini_preview_recovers_after_setup_failure_and_expired_lease(
    pg_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "target.py").write_text("def run():\n    return 'public'\n")
    stack = CatalogStack(pg_engine, tmp_path)
    snapshot = stack.prepared()
    settings = Settings(
        database_url=pg_engine.url.render_as_string(hide_password=False),
        plan_generation_enabled=True,
        semantic_provider="gemini",
        gemini_api_key="fixture-only",
        plan_max_concurrency=1,
    )
    with TestClient(create_app(settings)) as client:
        root = f"/api/v1/projects/{stack.project.id}/plans"
        response = client.post(
            root,
            json={
                "intent": {"objective": "Plan a small change", "snapshot_id": str(snapshot.id)},
            },
        )
        plan = UUID(response.json()["id"])
        path = f"{root}/{plan}"
        assert client.post(f"{path}/prepare", json={}).status_code == 200
        service = planning_runtime(client.app.state)

        def fail() -> None:
            raise ToolError("FIXTURE_PROVIDER_SETUP_FAILED")

        with monkeypatch.context() as patch:
            patch.setattr(service.planning, "generator", fail)
            assert client.post(f"{path}/preview", json={}).json()["detail"]["code"] == (
                "FIXTURE_PROVIDER_SETUP_FAILED"
            )
        assert not client.get(path).json()["active"]

        def interrupted(state: PlanState) -> PlanState:
            state.active_lease = uuid4()
            state.active_until = time() - 1
            return state

        service.store.change(stack.project.id, plan, interrupted)
        preview = client.post(f"{path}/preview", json={})
        assert preview.status_code == 200, preview.text
        assert preview.json()["provider"] == "gemini"
        assert "INTERRUPTED_PLAN_OPERATION" in client.get(path).json()["gaps"]


def test_scoped_witnesses_under_fanout_without_full_graph(
    pg_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from buildlens.infrastructure.runtime import architecture_rules_service

    total = 128
    entries = {
        f"backend/app/parts/p{index:03}.py": (
            "def get_item(value):\n    return value\n\n"
            f"def prepare_{index:03}():\n    return get_item({index})\n"
        )
        for index in range(total)
    }
    entries["backend/app/parts/__init__.py"] = ""
    entries["backend/app/fanout.py"] = (
        "\n".join(f"from app.parts import p{index:03}" for index in range(total)) + "\n"
    )
    decoys = {
        f"backend/app/scale/q{index:04}.py": (
            "def source(value):\n    return value\n\n"
            + "\n".join(
                f"def use_{symbol}(value):\n    return source(value)\n" for symbol in range(4)
            )
        )
        for index in range(1700)
    }
    entries["backend/app/hub.py"] = "def producer(value):\n    return value\n\n" + "\n".join(
        f"def consumer_{index}(value):\n    return producer(value)\n" for index in range(128)
    )
    corpus = FLOW_REPOSITORY | entries | decoys
    stack = FlowStack(pg_engine, tmp_path, corpus)
    load_start = monotonic()
    run = stack.build()
    built_seconds = monotonic() - load_start
    settings = Settings(database_url=pg_engine.url.render_as_string(hide_password=False))
    runtime = LocalRuntime(settings)

    def no_hydration(*args: object, **kwargs: object) -> None:
        raise AssertionError("Attempt to hydrate a complete graph")

    try:
        architecture_rules_service(runtime).declare(
            stack.project_id,
            [
                {
                    "name": "API boundary",
                    "kind": "forbid",
                    "from": ["backend/app/api.py"],
                    "to": ["backend/app/service.py"],
                }
            ],
        )
        service = planning_runtime(runtime)
        monkeypatch.setattr(service.intelligence.architecture, "graph", no_hydration)
        monkeypatch.setattr(service.intelligence.traces, "trace", no_hydration)
        scope = Scope(stack.project_id, stack.snapshot_id, "plan")
        anchor = stack.edges(run)
        edge = next(row for row in anchor if row.relation == "calls_endpoint")
        started = monotonic()
        rule = service.dispatcher.invoke(
            scope,
            "query_architecture",
            {
                "view": "rules",
                "keys": ["module:backend/app/api.py"],
            },
            Work(monotonic() + 8),
        )
        exposure = service.dispatcher.invoke(
            scope,
            "trace_flow",
            {
                "keys": [edge.source_key],
                "direction": "out",
            },
            Work(monotonic() + 8),
        )
        partial = service.dispatcher.invoke(
            scope,
            "query_architecture",
            {
                "keys": ["module:backend/app/fanout.py"],
                "direction": "out",
                "limit": 5,
            },
            Work(monotonic() + 8),
        )
        assert rule.data and rule.data["rules"][0]["status"] == "supported_violation", rule
        assert exposure.data and any(
            row["kind"] == "calls_endpoint" for row in exposure.data["relationships"]
        )
        assert partial.data and partial.data["relationships"] and partial.data["frontier"]
        assert len(partial.data["relationships"]) == 5
        byte_count = sum(item.receipt.result_bytes for item in (rule, exposure, partial))
        # Verify repeat, exhausted-budget, and cancellation outcomes.
        repeat = service.dispatcher.invoke(
            scope,
            "trace_flow",
            {"keys": [edge.source_key], "direction": "out"},
            Work(monotonic() + 8),
        )
        assert repeat.receipt.result_digest == exposure.receipt.result_digest
        from threading import Event

        stopped = Event()
        stopped.set()
        exhausted = service.dispatcher.invoke(
            scope,
            "trace_flow",
            {"keys": [edge.source_key]},
            Work(monotonic() - 1),
        )
        cancelled = service.dispatcher.invoke(
            scope,
            "trace_flow",
            {"keys": [edge.source_key]},
            Work(monotonic() + 8, stopped),
        )
        assert exhausted.receipt.outcome == "timeout" and cancelled.receipt.outcome == "cancelled"
        plan = service.planning.create(
            scope.project,
            Intent(
                snapshot_id=scope.snapshot,
                objective="Keep the items consumer compatible",
                locators=["backend/app/api.py", "frontend/src/items.ts"],
                constraints=[
                    Requirement(id="compat", family="api", text="Keep old items callers working")
                ],
            ),
            uuid4(),
        )
        plan_id = UUID(str(plan["id"]))
        prepared = service.planning.prepare(scope.project, plan_id)
        assert any(item["reason"] == "EXISTING_RULE_VIOLATION" for item in prepared["obligations"])
        assert any(
            row["kind"] == "calls_endpoint"
            for item in prepared["analysis"]
            for row in item.get("relationships", [])
        )
        revision = service.planning.publish(scope.project, plan_id)
        assert revision["revision"]["completeness"] == "qualified"
        assert any(item["evidence"] for item in revision["revision"]["obligations"])
        assert len(anchor) > 20000
        from collections import Counter

        from sqlalchemy import text

        from buildlens.application.work_ledger import Ledger
        from buildlens.domain.investigation import profile

        cursor = partial.data["continuations"][0]
        continued = service.dispatcher.invoke(
            scope,
            "query_architecture",
            {
                "keys": [cursor["node"]],
                "direction": cursor["direction"],
                "limit": 5,
                "cursor": cursor,
            },
            Work(monotonic() + 8),
        )
        assert continued.data, continued
        assert not (
            {row["key"] for row in partial.data["relationships"]}
            & {row["key"] for row in continued.data["relationships"]}
        )
        hub = Counter(row.target_key for row in anchor if row.target_key).most_common(1)[0][0]
        ledger = Ledger(profile("deeper").work_limits())
        flow_first = service.dispatcher.invoke(
            scope,
            "trace_flow",
            {
                "keys": [hub],
                "direction": "in",
                "limit": 3,
            },
            Work(monotonic() + 8, ledger=ledger),
        )
        assert flow_first.data and flow_first.data["continuations"], flow_first.model_dump_json()
        cursor = flow_first.data["continuations"][0]
        flow_next = service.dispatcher.invoke(
            scope,
            "trace_flow",
            {
                "keys": [hub],
                "direction": "in",
                "limit": 3,
                "cursor": cursor,
            },
            Work(monotonic() + 8, ledger=ledger),
        )
        assert flow_next.data, flow_next.model_dump_json()
        assert not (
            {row["key"] for row in flow_first.data["relationships"]}
            & {row["key"] for row in flow_next.data["relationships"]}
        )
        with runtime.session_factory() as session:
            plan = session.execute(
                text(
                    "EXPLAIN (FORMAT JSON) SELECT ordinal FROM flow_edges "
                    "WHERE flow_run_id=:run AND target_key=:key AND ordinal>:after "
                    "ORDER BY ordinal LIMIT 4"
                ),
                {"run": run.id, "key": hub, "after": cursor["after"]},
            ).scalar_one()
            assert "ix_flow_agenda_target" in str(plan), plan
        from buildlens.domain.investigation import Intent as InvestigationIntent

        local = service.investigator.create(
            scope.project,
            InvestigationIntent(
                snapshot_id=scope.snapshot,
                question="Inspect the modeled hub and its callers",
                flow_keys=[hub],
            ),
            uuid4(),
        )
        for _ in range(16):
            if local.status != "running":
                break
            local = service.investigator.slice(scope.project, local.id, local.checkpoint, uuid4())
        assert local.status == "completed" and local.report
        assert local.effective_profile.name == "local" and local.usage.get("store_batches", 0) <= 96
        deeper = service.investigator.create(
            scope.project,
            InvestigationIntent(
                snapshot_id=scope.snapshot,
                question="Inspect modeled request and producer relationships",
                flow_keys=[edge.source_key],
                profile="deeper",
            ),
            uuid4(),
        )
        assert deeper.effective_profile.store_batches == 320
        for _ in range(20):
            if deeper.status != "running":
                break
            deeper = service.investigator.slice(
                scope.project, deeper.id, deeper.checkpoint, uuid4()
            )
        assert deeper.status == "completed" and deeper.report
        adjacency: dict[str, set[str]] = {}
        for reference in deeper.evidence:
            row = reference.captured
            if row and row.get("source") and row.get("target"):
                source, target = str(row["source"]), str(row["target"])
                adjacency.setdefault(source, set()).add(target)
                adjacency.setdefault(target, set()).add(source)
        distance = {edge.source_key: 0}
        queue = [edge.source_key]
        for key in queue:
            for neighbor in adjacency.get(key, set()):
                if neighbor not in distance:
                    distance[neighbor] = distance[key] + 1
                    queue.append(neighbor)
        assert max(distance.values()) > 2, (distance, deeper.limits, deeper.usage)
        print(
            f"investigation_hops={max(distance.values())}, "
            f"local_usage={local.usage}, deeper_usage={deeper.usage}"
        )
        print(f"continuation_work={ledger.snapshot()}")
        print(
            f"scoped corpus={len(corpus)} files, flow_edges={len(anchor)}, "
            f"build_seconds={built_seconds:.3f}, scoped_seconds={monotonic() - started:.3f}, "
            f"response_bytes={byte_count}"
        )
    finally:
        asyncio.run(runtime.close())


@pytest.mark.parametrize("pg_engine", ["0021_impact_provenance"], indirect=True)
def test_migration_keeps_existing_impact_report(
    pg_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from alembic.config import Config

    from alembic import command
    from buildlens.application.impact import (
        AnalysisRequest,
        ImpactService,
        PrepareRequest,
        SnapshotSelection,
    )
    from buildlens.infrastructure.persistence.impact import SqlAlchemyImpactStore
    from buildlens.infrastructure.structural.impact import syntax_contract
    from buildlens.infrastructure.structural.supervisor import SupervisedSourceReader

    (tmp_path / "target.py").write_text("def target(count=1):\n    return count\n")
    finish_seeding = seed_legacy_schema(pg_engine, monkeypatch)
    stack = CatalogStack(pg_engine, tmp_path)
    snapshot = stack.prepared()
    selection = SnapshotSelection(snapshot_id=snapshot.id)
    impact = ImpactService(
        SqlAlchemyImpactStore(pg_engine), SupervisedSourceReader, syntax_contract()
    )
    impact.prepare(stack.project.id, PrepareRequest(selection=selection, locators=["target.py"]))
    report = impact.analyze(
        stack.project.id,
        AnalysisRequest(
            mode="hypothesis",
            before=selection,
            locators=["target.py"],
            confirm=True,
            save=True,
            operations=[{"kind": "require_parameter", "target": "target", "member": "count"}],
        ),
    )
    root = Path(__file__).parents[2]
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "alembic"))
    finish_seeding()
    command.upgrade(config, "head")
    retained = impact.show(stack.project.id, report["result_digest"], verify=True)
    assert retained["status"] == "verified"
