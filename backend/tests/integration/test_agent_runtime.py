"""Real saver qualification: restart, competing driver, native publication and quotas."""

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import sessionmaker

from buildlens.application.agent_runtime import LangGraphRuntime, NativeWorkflow
from buildlens.application.tools import ToolError
from buildlens.domain.agent_runtime import RuntimeConflict, Workflow, WorkflowSpec
from buildlens.infrastructure.persistence.agent_runtime import WorkflowStore
from buildlens.infrastructure.runtime_checkpoints import connect, saver_session, setup

pytestmark = pytest.mark.integration


def test_postgres_restart_interrupt_ownership_replay_and_competing_driver(
    pg_engine: Engine,
) -> None:
    project = uuid4()
    with pg_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO projects(id,name,root_path,updated_at) "
                "VALUES (:id,'runtime',:path,:now)"
            ),
            {"id": project, "path": "/tmp/runtime-" + project.hex, "now": datetime.now(UTC)},
        )
    dsn = pg_engine.url.set(drivername="postgresql").render_as_string(hide_password=False)
    records = WorkflowStore(sessionmaker(pg_engine))
    counts: list[UUID] = []

    class Native:
        async def authority(self, workflow: Workflow) -> None:
            pass

        async def inspect(self, workflow: Workflow) -> dict[str, Any]:
            return {"phase": "source", "pending_ref": ""}

        async def plan(self, workflow: Workflow, state: dict[str, Any]) -> dict[str, Any]:
            return {"kind": "read", "confirmation": ""}

        async def execute(
            self, workflow: Workflow, operation: UUID, inputs: dict[str, Any]
        ) -> dict[str, Any]:
            counts.append(operation)
            return {"phase": "source", "evidence": {str(operation): "receipt"}}

        async def reconcile(self, *args: Any) -> dict[str, Any] | None:
            return None

        async def cancel(self, *args: Any) -> None:
            pass

        async def preview(self, workflow: Workflow, review: str) -> dict[str, Any]:
            return {"confirmation": "", "review": review}

        def revision_authority(self, workflow: Workflow) -> str:
            return workflow.spec.revision

    async def run() -> None:
        await setup(dsn, make_url(dsn).username)
        native = cast(NativeWorkflow, Native())
        service = LangGraphRuntime(records, native, dsn, dsn)
        state = await service.create(
            project,
            WorkflowSpec(
                definition="investigation", native_run=uuid4(), revision="a" * 64, max_steps=2
            ),
            uuid4(),
        )
        request = uuid4()
        state = await service.advance(project, state.id, state.generation, request)
        assert state.status == "paused" and len(counts) == 1
        assert (await service.advance(project, state.id, 0, request)).generation == state.generation
        assert len(counts) == 1
        with pytest.raises(ToolError, match="RUNTIME_NOT_FOUND"):
            records.get(uuid4(), state.id)
        thread = records.thread(state)
        async with saver_session(dsn, thread):
            with pytest.raises(RuntimeConflict, match="DRIVER_BUSY"):
                async with saver_session(dsn, thread):
                    pass
        # New coordinator + new saver connection reopen the persisted graph/subgraph.
        service = LangGraphRuntime(records, native, dsn, dsn)
        state = await service.advance(project, state.id, state.generation, uuid4())
        assert state.status == "paused" and len(counts) == 2
        state = await service.advance(project, state.id, state.generation, uuid4())
        assert state.status == "complete" and state.phase == "budget_exhausted"
        assert len(counts) == 2
        async with await connect(dsn) as conn:
            cursor = await conn.execute(
                "SELECT bytes FROM thread_storage WHERE thread_id=%s", (thread,)
            )
            usage = await cursor.fetchone()
            assert usage is not None and usage["bytes"] > 0
            with pytest.raises(psycopg.Error):
                await conn.execute(
                    "UPDATE thread_storage SET allowance=1 WHERE thread_id=%s", (thread,)
                )
        from datetime import timedelta

        from buildlens.infrastructure.runtime_maintenance import maintenance

        with records.sessions.begin() as session:
            records._write(session, state, terminal_at=datetime.now(UTC) - timedelta(days=8))
        result = await maintenance(records, dsn, dsn, project, collect=True)
        assert result["collected"] == [str(state.id)]
        assert records.get(project, state.id).collected

    asyncio.run(run())


def test_native_publication_crash_reopens_without_dispatch_and_preserves_paused_history(
    pg_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    from buildlens.infrastructure.runtime_maintenance import maintenance

    project = uuid4()
    with pg_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO projects(id,name,root_path,updated_at) "
                "VALUES (:id,'recovery',:path,:now)"
            ),
            {"id": project, "path": "/tmp/runtime-" + project.hex, "now": datetime.now(UTC)},
        )
    dsn = pg_engine.url.set(drivername="postgresql").render_as_string(hide_password=False)
    store = WorkflowStore(sessionmaker(pg_engine))
    published: dict[UUID, dict[str, Any]] = {}
    calls: list[UUID] = []

    class Native:
        async def authority(self, workflow: Workflow) -> None:
            pass

        async def inspect(self, workflow: Workflow) -> dict[str, Any]:
            return {"phase": "source"}

        async def plan(self, workflow: Workflow, state: dict[str, Any]) -> dict[str, Any]:
            return {"kind": "read", "confirmation": ""}

        async def execute(
            self, workflow: Workflow, operation: UUID, inputs: dict[str, Any]
        ) -> dict[str, Any]:
            calls.append(operation)
            published[operation] = {"phase": "approval_required", "pending_ref": "native:approval"}
            return published[operation]

        async def reconcile(
            self, workflow: Workflow, operation: UUID, inputs: dict[str, Any]
        ) -> dict[str, Any] | None:
            return published.get(operation)

        async def cancel(self, *args: Any) -> None:
            pass

        async def preview(self, workflow: Workflow, review: str) -> dict[str, Any]:
            return {"confirmation": "", "review": review}

        def revision_authority(self, workflow: Workflow) -> str:
            return workflow.spec.revision

    trace_requests: list[bool] = []

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        trace_requests.append(True)
        raise AssertionError("External tracing is forbidden")

    import httpx
    import requests

    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "synthetic-test-key")
    monkeypatch.setenv("LANGSMITH_ENDPOINT", "https://trace.invalid")
    monkeypatch.setattr(httpx.Client, "send", forbidden)
    monkeypatch.setattr(httpx.AsyncClient, "send", forbidden)
    monkeypatch.setattr(requests.Session, "send", forbidden)

    async def run() -> None:
        await setup(dsn, make_url(dsn).username)
        native = cast(NativeWorkflow, Native())
        service = LangGraphRuntime(store, native, dsn, dsn)
        state = await service.create(
            project,
            WorkflowSpec(definition="investigation", native_run=uuid4(), revision="a" * 64),
            uuid4(),
        )
        record = store.record

        def crash(*args: Any) -> Any:
            raise RuntimeError("crash after native publication")

        monkeypatch.setattr(store, "record", crash)
        with pytest.raises(RuntimeError):
            await service.advance(project, state.id, 0, uuid4())
        state = store.get(project, state.id)
        assert state.status == "recovery_required" and len(calls) == 1
        monkeypatch.setattr(store, "record", record)
        state = await service.advance(project, state.id, state.generation, uuid4(), recover=True)
        assert state.status == "paused" and state.pending_ref == "native:approval"
        assert len(calls) == 1
        decision = store.decide(state, uuid4(), state.generation, "b" * 64)
        assert len(calls) == 1
        with pytest.raises(ToolError):
            store.decide(state, decision.id, state.generation, "c" * 64)
        result = await maintenance(store, dsn, dsn, project, days=1, collect=True)
        assert result["collected"] == []
        assert not trace_requests

    asyncio.run(run())


def test_scoped_saver_role_api_pairing_csrf_replay_and_read_only_reconnect(
    pg_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from fastapi.testclient import TestClient
    from psycopg import sql
    from pydantic import SecretStr

    from buildlens.api.main import create_app
    from buildlens.core.config import Settings

    project, other = uuid4(), uuid4()
    role, password = "runtime_test_" + uuid4().hex, uuid4().hex
    owner = pg_engine.url.set(drivername="postgresql").render_as_string(hide_password=False)
    saver = pg_engine.url.set(
        drivername="postgresql", username=role, password=password
    ).render_as_string(hide_password=False)
    with psycopg.connect(owner, autocommit=True) as conn:
        # A password keeps the scoped login valid under scram/md5 as well as trust auth.
        conn.execute(
            sql.SQL(
                "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT"
            ).format(sql.Identifier(role), sql.Literal(password))
        )
    with pg_engine.begin() as conn:
        for identity in (project, other):
            conn.execute(
                text(
                    "INSERT INTO projects(id,name,root_path,updated_at) "
                    "VALUES (:id,'api',:path,:now)"
                ),
                {"id": identity, "path": "/tmp/api-" + identity.hex, "now": datetime.now(UTC)},
            )
    calls: list[UUID] = []

    class Native:
        def __init__(self, *args: Any, **options: Any) -> None:
            pass

        async def authority(self, workflow: Workflow) -> None:
            pass

        async def inspect(self, workflow: Workflow) -> dict[str, Any]:
            return {"phase": "source"}

        async def plan(self, workflow: Workflow, state: dict[str, Any]) -> dict[str, Any]:
            return {"kind": "source", "confirmation": ""}

        async def execute(
            self, workflow: Workflow, operation: UUID, inputs: dict[str, Any]
        ) -> dict[str, Any]:
            calls.append(operation)
            return {"phase": "complete", "evidence": {}}

        async def reconcile(self, *args: Any) -> dict[str, Any] | None:
            return None

        async def cancel(self, *args: Any) -> None:
            pass

    monkeypatch.setattr("buildlens.api.runtime_routes.NativeServices", Native)
    monkeypatch.setattr(
        "buildlens.api.runtime_routes.planning_runtime",
        lambda _: SimpleNamespace(investigator=None),
    )
    try:
        asyncio.run(setup(owner, role))
        with psycopg.connect(saver) as conn:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute("SELECT * FROM public.projects")
        settings = Settings(
            database_url=pg_engine.url.render_as_string(hide_password=False),
            build_enabled=True,
            build_operator_token=SecretStr("z" * 48),
            runtime_enabled=True,
            runtime_database_url=SecretStr(saver),
        )
        with TestClient(create_app(settings)) as client:
            path = f"/api/v1/projects/{project}/runtime/workflows"
            assert client.get(path).status_code == 401
            token = {"Authorization": "Bearer " + "z" * 48}
            paired = client.post(
                "/api/v1/build-sessions/pair", headers=token, json={"project": str(project)}
            ).json()
            session = client.post(
                "/api/v1/build-sessions/activate", json={"code": paired["code"]}
            ).json()
            body = {
                "generation": 0,
                "request": str(uuid4()),
                "spec": {
                    "definition": "investigation",
                    "native_run": str(uuid4()),
                    "revision": "a" * 64,
                },
            }
            assert client.post(path, json=body).status_code == 403
            headers = {"X-Build-CSRF": session["csrf"]}
            response = client.post(path, headers=headers, json=body)
            assert response.status_code == 200, response.text
            state = response.json()
            assert "thread_id" not in state and "checkpoint_ns" not in state
            other_path = f"/api/v1/projects/{other}/runtime/workflows/{state['id']}"
            assert client.get(other_path).status_code == 403
            intent = {"generation": state["generation"], "request": str(uuid4())}
            result = client.post(
                path + "/" + state["id"] + "/advance", headers=headers, json=intent
            )
            assert result.status_code == 200, result.text
            assert result.json()["status"] == "complete" and len(calls) == 1
            duplicate = client.post(
                path + "/" + state["id"] + "/advance", headers=headers, json=intent
            )
            assert duplicate.status_code == 200 and len(calls) == 1
            stream = client.get(path + "/" + state["id"] + "/stream")
            assert (
                stream.status_code == 200 and "event: projection" in stream.text and len(calls) == 1
            )
            leaked = client.post(
                path + "/" + state["id"] + "/advance",
                headers=headers,
                json={**intent, "thread_id": "attacker"},
            )
            assert leaked.status_code == 422
    finally:
        with psycopg.connect(owner, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
            conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def test_production_graph_uses_real_metered_investigator_context(
    pg_engine: Engine, tmp_path: Path
) -> None:
    import subprocess

    from fastapi.testclient import TestClient

    from buildlens.api.main import create_app
    from buildlens.application.runtime_native import NativeServices
    from buildlens.core.config import Settings
    from buildlens.domain.investigation import Intent
    from buildlens.infrastructure.planning_runtime import planning_runtime
    from tests.semantic_support import CatalogStack

    source = tmp_path / "source"
    source.mkdir()
    (source / "service.py").write_text("def calculate():\n    return 2\n")
    subprocess.run(["/usr/bin/git", "init", "-q", str(source)], check=True)
    stack = CatalogStack(pg_engine, source)
    snapshot = stack.prepared()
    settings = Settings(database_url=pg_engine.url.render_as_string(hide_password=False))
    dsn = pg_engine.url.set(drivername="postgresql").render_as_string(hide_password=False)
    with TestClient(create_app(settings)) as client:
        native = planning_runtime(client.app.state).investigator
        context = native.create(
            stack.project.id,
            Intent(
                snapshot_id=snapshot.id,
                question="Where is calculate declared?",
                identifiers=["calculate"],
            ),
            uuid4(),
        )

        async def run() -> Workflow:
            await setup(dsn, pg_engine.url.username)
            records = WorkflowStore(client.app.state.session_factory)
            runtime = LangGraphRuntime(records, NativeServices(native), dsn, dsn)
            state = await runtime.create(
                stack.project.id,
                WorkflowSpec(
                    definition="investigation", native_run=context.id, revision=str(snapshot.id)
                ),
                uuid4(),
            )
            for _ in range(24):
                state = await runtime.advance(stack.project.id, state.id, state.generation, uuid4())
                if state.status == "complete":
                    break
                assert state.status == "paused" and not state.pending_ref
            assert state.status == "complete"
            result = native.store.get(stack.project.id, context.id)
            assert result.status == "completed" and result.receipts
            assert result.usage["native_attempts"] > 0
            return state

        asyncio.run(run())
