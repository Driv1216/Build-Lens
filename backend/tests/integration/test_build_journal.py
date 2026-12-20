"""Exercise the additive Build schema and journal against disposable PostgreSQL."""

import importlib.util
import os
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from buildlens.api.main import create_app
from buildlens.application.tools import ToolError
from buildlens.core.config import Settings
from buildlens.domain.build_budget import SMALL
from buildlens.domain.build_run import BuildGrant, BuildRun, TaskProgress, WriteScope
from buildlens.infrastructure.persistence.builds import SqlAlchemyBuilds

pytestmark = pytest.mark.integration


@pytest.fixture
def journal() -> Iterator[SqlAlchemyBuilds]:
    url = os.environ.get("BUILDLENS_BUILD_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set BUILDLENS_BUILD_TEST_DATABASE_URL for the disposable Build journal gate")
    engine = create_engine(url)
    schema = "build_journal_" + uuid4().hex
    with engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    scoped = engine.execution_options(schema_translate_map=None)
    # Each connection stays inside this test-owned schema.
    from sqlalchemy import event

    @event.listens_for(engine, "checkout")
    def set_scope(connection: object, record: object, proxy: object) -> None:
        with connection.cursor() as cursor:  # type: ignore[attr-defined]
            cursor.execute(f'SET search_path TO "{schema}"')

    try:
        with scoped.begin() as connection:
            connection.execute(
                text(
                    "CREATE TABLE projects (id UUID PRIMARY KEY, "
                    "root_path TEXT DEFAULT '/tmp/buildlens-journal-source')"
                )
            )
            connection.execute(
                text(
                    "CREATE TABLE engineering_plan_revisions "
                    "(project_id UUID, plan_id UUID, id UUID, payload JSONB, "
                    "PRIMARY KEY(project_id, plan_id, id))"
                )
            )
            path = Path(__file__).parents[2] / "alembic/versions/0024_build_runs.py"
            spec = importlib.util.spec_from_file_location("build_migration", path)
            assert spec and spec.loader
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.op = Operations(MigrationContext.configure(connection))  # type: ignore[attr-defined]
            module.upgrade()
        yield SqlAlchemyBuilds(sessionmaker(scoped, expire_on_commit=False))
    finally:
        with engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        engine.dispose()


def test_actual_journal_rejects_stale_publish_and_replays_immutable_result(
    journal: SqlAlchemyBuilds,
) -> None:
    project, run, plan, revision = (uuid4() for _ in range(4))
    grant = BuildGrant(
        project=project,
        run=run,
        plan=plan,
        revision=revision,
        revision_digest="a" * 64,
        strategy="source",
        baseline="b" * 64,
        budget=SMALL,
        scope=WriteScope(paths=("main.py",), effects=("replace",)),
    )
    with journal.sessions.begin() as session:
        session.execute(text("INSERT INTO projects(id) VALUES (:project)"), {"project": project})
        session.execute(
            text("INSERT INTO engineering_plan_revisions VALUES (:project, :plan, :revision)"),
            {"project": project, "plan": plan, "revision": revision},
        )
    state = BuildRun(
        grant=grant,
        checkpoint=grant.baseline,
        tasks=(TaskProgress(id="source", prerequisites=()),),
    )
    assert journal.create(state) == state
    assert journal.create(state) == state
    request = uuid4()
    ready = state.changed(status="ready")
    assert journal.compare_swap(state, ready, request, "approved", "command") == ready
    assert journal.replay(project, run, request, "command") == ready
    with pytest.raises(ToolError, match="BUILD_IDEMPOTENCY_CONFLICT"):
        journal.replay(project, run, request, "altered")
    with pytest.raises(ToolError, match="BUILD_GENERATION_CHANGED"):
        journal.compare_swap(state, ready, uuid4(), "approved", "other")
    cancelled = ready.changed(status="cancelled")
    journal.compare_swap(ready, cancelled, uuid4(), "cancelled", "stop")
    assert journal.get(project, run) == cancelled
    assert journal.replay(project, run, request, "command") == ready


def test_authenticated_api_cancellation_uses_the_durable_journal(
    journal: SqlAlchemyBuilds,
    tmp_path: Path,
) -> None:
    project, run, plan, revision = (uuid4() for _ in range(4))
    grant = BuildGrant(
        project=project,
        run=run,
        plan=plan,
        revision=revision,
        revision_digest="a" * 64,
        strategy="source",
        baseline="b" * 64,
        budget=SMALL,
        scope=WriteScope(paths=("main.py",), effects=("replace",)),
    )
    with journal.sessions.begin() as session:
        session.execute(text("INSERT INTO projects(id) VALUES (:project)"), {"project": project})
        session.execute(
            text("INSERT INTO engineering_plan_revisions VALUES (:project, :plan, :revision)"),
            {"project": project, "plan": plan, "revision": revision},
        )
    state = BuildRun(
        grant=grant, checkpoint=grant.baseline, tasks=(TaskProgress(id="source", prerequisites=()),)
    )
    journal.create(state)
    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    settings = Settings(
        database_url="postgresql+psycopg://test@127.0.0.1:1/test",
        build_enabled=True,
        build_operator_token=SecretStr("z" * 48),
        build_workspace_root=str(root),
    )
    app = create_app(settings)
    path = f"/api/v1/projects/{project}/builds/{run}"
    with TestClient(app) as client:
        app.state.session_factory = journal.sessions
        headers = {"Authorization": "Bearer " + "z" * 48}
        assert client.get(path, headers=headers).json()["status"] == "approval_required"
        command = {"generation": 0, "request": str(uuid4())}
        response = client.post(path + "/cancel", json=command, headers=headers)
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "cancelled"
        assert response.headers["Cache-Control"] == "no-store"
        assert (
            client.post(path + "/cancel", json=command, headers=headers).json() == response.json()
        )
        stale = client.post(
            path + "/cancel", json={"generation": 0, "request": str(uuid4())}, headers=headers
        )
        assert stale.status_code == 409
        assert journal.get(project, run).status == "cancelled"
