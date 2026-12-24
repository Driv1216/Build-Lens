"""Native Plan → private candidate → independently approved verification journal.

The scripted runner checks lifecycle integrity only; it supplies no engineering
quality or production guest-isolation evidence.
"""

import os
import subprocess
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, select, text

from alembic import command
from buildlens.api.main import create_app
from buildlens.application.build_obligations import compile_obligations
from buildlens.application.build_verification import VerificationEngine
from buildlens.application.builds import BuildService
from buildlens.application.tools import ToolError
from buildlens.core.config import Settings
from buildlens.domain.build_verification import CheckSpec
from buildlens.infrastructure.build_checkpoints import GitCheckpoints
from buildlens.infrastructure.build_receipts import HostReceiptKey, ReceiptVerifier
from buildlens.infrastructure.persistence.build_agent import RETURNS
from buildlens.infrastructure.persistence.build_verification import (
    RECEIPTS,
    SqlAlchemyVerifications,
)
from buildlens.infrastructure.persistence.builds import SqlAlchemyBuilds
from tests.legacy_schema import seed_legacy_schema
from tests.semantic_support import CatalogStack
from tests.unit.test_build_agent import Provider
from tests.unit.test_build_verification_engine import Runner

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("pg_engine", ["0023_investigations"], indirect=True)
def test_upgrade_preserves_approved_plan_and_normal_build_controls(
    pg_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, private = tmp_path / "source", tmp_path / "private"
    source.mkdir()
    private.mkdir(mode=0o700)
    (source / "service.py").write_text(
        "def calculate():\n    return 1\n\nif __name__ == '__main__':\n    print(calculate())\n"
    )
    subprocess.run(["/usr/bin/git", "init", "-q", str(source)], check=True)
    finish_seeding = seed_legacy_schema(pg_engine, monkeypatch)
    stack = CatalogStack(pg_engine, source)
    snapshot = stack.prepared()
    settings = Settings(
        database_url=pg_engine.url.render_as_string(hide_password=False),
        build_enabled=True,
        build_generation_enabled=True,
        build_operator_token=SecretStr("z" * 48),
        build_workspace_root=str(private),
        build_runtime_root=os.environ.get("BUILDLENS_TEST_NATIVE_RUNTIME"),
    )
    project = stack.project.id
    root = f"/api/v1/projects/{project}"
    with TestClient(create_app(settings)) as client:
        plan = client.post(
            root + "/plans",
            json={
                "intent": {
                    "snapshot_id": str(snapshot.id),
                    "objective": "Return two",
                }
            },
        ).json()["id"]
        path = root + "/plans/" + plan
        assert client.post(path + "/prepare", json={}).status_code == 200
        draft = {
            "recommended": "change",
            "strategies": [
                {
                    "id": "change",
                    "title": "Update return",
                    "rationale": "Requested behavior",
                    "tasks": [
                        {"id": "source", "title": "Implement return", "phase": "implementation"}
                    ],
                }
            ],
        }
        response = client.post(path + "/draft", json=draft)
        assert response.status_code == 200, response.text
        response = client.post(path + "/publish", json={})
        assert response.status_code == 200, response.text
        published = response.json()
        revision = published["revision"]["id"]
        revision_path = path + "/revisions/" + revision
        # Seed the exact legacy approval contract on the pre-upgrade schema.
        from buildlens.domain.source import digest
        from buildlens.infrastructure.persistence.models import (
            EngineeringApprovalRecord,
            EngineeringRevisionRecord,
        )

        with client.app.state.session_factory.begin() as session:
            row = session.get(EngineeringRevisionRecord, (project, UUID(plan), UUID(revision)))
            row.payload = {**row.payload, "contract": "plan.v1"}
            row.payload_digest = published["digest"] = digest(row.payload)
            session.add(
                EngineeringApprovalRecord(
                    project_id=project,
                    plan_id=UUID(plan),
                    revision_id=UUID(revision),
                    revision_digest=row.payload_digest,
                )
            )
        retained = client.get(revision_path).json()
        config = Config(str(Path(__file__).parents[2] / "alembic.ini"))
        config.set_main_option("script_location", str(Path(__file__).parents[2] / "alembic"))
        command.upgrade(config, "0027_build_agent_returns")
        assert client.get(revision_path).json() == retained
        with pg_engine.connect() as connection:
            assert (
                connection.scalar(text("SELECT version_num FROM alembic_version"))
                == "0027_build_agent_returns"
            )
        headers = {"Authorization": "Bearer " + "z" * 48}
        response = client.post(
            root + "/builds/preview",
            headers=headers,
            json={
                "plan": plan,
                "revision": revision,
                "revision_digest": published["digest"],
                "strategy": "change",
                "scope": {"paths": ["service.py"], "effects": ["replace"]},
            },
        )
        assert response.status_code == 200, response.text
        grant = response.json()
        response = client.post(root + "/builds", headers=headers, json=grant)
        assert response.status_code == 200, response.text
        run = response.json()
        from buildlens.domain.build_run import BuildGrant

        build_path = root + "/builds/" + run["grant"]["run"]
        confirmation = BuildGrant.model_validate(grant).fingerprint
        response = client.post(
            build_path + "/approve",
            headers=headers,
            json={
                "generation": run["generation"],
                "request": str(uuid4()),
                "confirmation": confirmation,
            },
        )
        assert response.status_code == 200, response.text
        run = response.json()
        analysis = client.post(
            build_path + "/candidate-analysis",
            headers=headers,
            json={
                "checkpoint": run["checkpoint"],
                "paths": ["service.py"],
            },
        )
        assert analysis.status_code == 200, analysis.text
        facts = analysis.json()["facts"][0]
        symbol = facts["symbols"][0]
        original = (source / "service.py").read_bytes()
        edited = client.post(
            build_path + "/edit",
            headers=headers,
            json={
                "generation": run["generation"],
                "request": str(uuid4()),
                "task": "source",
                "batch": {
                    "checkpoint": run["checkpoint"],
                    "operations": [
                        {
                            "effect": "replace",
                            "path": "service.py",
                            "expected_blob": facts["blob"],
                            "symbol": symbol["name"],
                            "start": symbol["start"],
                            "old": original[symbol["start"] : symbol["end"]].decode(),
                            "text": "def calculate():\n    return 2",
                        }
                    ],
                },
            },
        )
        assert edited.status_code == 200, edited.text
        assert (source / "service.py").read_bytes() == original
        run = edited.json()
        provider = Provider()
        provider.body = {
            "rationale": "The retained source edit implements the task",
            "action": {
                "kind": "task_implemented",
                "task": "source",
            },
        }
        monkeypatch.setattr("buildlens.api.build_routes.semantic_generator", lambda _: provider)
        preview = client.post(
            build_path + "/agent/preview",
            headers=headers,
            json={
                "generation": run["generation"],
                "request": str(uuid4()),
                "paths": ["service.py"],
            },
        )
        assert preview.status_code == 200, preview.text
        pending = preview.json()
        assert provider.calls == 0
        generated = client.post(
            build_path + "/agent/generate",
            headers=headers,
            json={
                "generation": pending["generation"],
                "request": str(uuid4()),
                "confirmation": pending["agent"]["pending"]["request_digest"],
            },
        )
        assert generated.status_code == 200, generated.text
        assert provider.calls == 1
        assert generated.json()["status"] == "ready"
        ready = client.post(
            build_path + "/agent/advance",
            headers=headers,
            json={
                "generation": generated.json()["generation"],
                "request": str(uuid4()),
            },
        )
        assert ready.status_code == 200, ready.text
        assert ready.json()["status"] == "ready_for_verification"
        with pg_engine.connect() as connection:
            assert connection.scalar(select(text("count(*)")).select_from(RETURNS)) == 1
            retained_returns = connection.execute(select(RETURNS)).mappings().all()
        retained_build = client.get(build_path, headers=headers).json()
        finish_seeding()
        command.upgrade(config, "head")
        assert client.get(build_path, headers=headers).json() == retained_build
        assert client.get(revision_path).json() == retained
        with pg_engine.connect() as connection:
            assert connection.execute(select(RETURNS)).mappings().all() == retained_returns
            assert (
                connection.scalar(text("SELECT version_num FROM alembic_version"))
                == ScriptDirectory.from_config(config).get_current_head()
            )
        store = SqlAlchemyBuilds(client.app.state.session_factory)
        builds = BuildService(store, lambda identifier: GitCheckpoints(private, identifier))
        build = store.get(project, UUID(grant["run"]))
        obligation = compile_obligations(store.approved_revision(build.grant), "change")[0]
        key_root = tmp_path / "keys"
        key_root.mkdir(mode=0o700)
        key = HostReceiptKey(key_root)
        verifier = ReceiptVerifier({key.key_id: key.public_key})
        journal = SqlAlchemyVerifications(client.app.state.session_factory)
        engine = VerificationEngine(
            builds, journal, Runner(key), verifier.authenticate, lambda _: True
        )
        check = CheckSpec(
            id="scripted-check",
            obligation=obligation,
            recipe="a" * 64,
            oracle="c" * 64,
            selectors="d" * 64,
            assertion="Scripted lifecycle result",
            evidence_kind="independent_probe",
        )
        state = engine.prepare(project, build.grant.run, uuid4(), "b" * 64, (check,))
        # The production graph owns the approval interrupt, then calls the same native engine.
        import asyncio

        from buildlens.application.agent_runtime import LangGraphRuntime
        from buildlens.application.runtime_native import NativeServices
        from buildlens.domain.agent_runtime import WorkflowSpec
        from buildlens.infrastructure.persistence.agent_runtime import WorkflowStore
        from buildlens.infrastructure.runtime_checkpoints import setup

        async def graph_verification() -> Any:
            dsn = pg_engine.url.set(drivername="postgresql").render_as_string(hide_password=False)
            await setup(dsn, pg_engine.url.username)
            records = WorkflowStore(client.app.state.session_factory)
            runtime = LangGraphRuntime(records, NativeServices(None, builds, engine), dsn, dsn)
            workflow = await runtime.create(
                project,
                WorkflowSpec(
                    definition="verification_repair",
                    native_run=build.grant.run,
                    revision=build.checkpoint,
                    verification=state.id,
                ),
                uuid4(),
            )
            workflow = await runtime.advance(project, workflow.id, 0, uuid4())
            assert workflow.status == "paused" and workflow.pending_ref == str(state.id)
            assert journal.get(project, build.grant.run, state.id).receipts == ()
            decision = records.decide(workflow, uuid4(), workflow.generation, state.approval_digest)
            prior_generation, resume_request = workflow.generation, uuid4()
            workflow = await runtime.advance(
                project, workflow.id, prior_generation, resume_request, decision.id
            )
            assert (
                await runtime.advance(
                    project, workflow.id, prior_generation, resume_request, decision.id
                )
                == workflow
            )
            while workflow.status == "paused":
                workflow = await runtime.advance(project, workflow.id, workflow.generation, uuid4())
            assert workflow.status == "complete" and workflow.phase == "verified"
            return journal.get(project, build.grant.run, state.id)

        report = asyncio.run(graph_verification())
        assert report.report is not None and report.report.status == "verified"
        from buildlens.domain.knowledge import Reference
        from buildlens.infrastructure.persistence.learning import Learning

        with client.app.state.session_factory.begin() as session:
            learning = Learning(session, project, verifier.authenticate)
            ref = Reference(kind="verification", id=report.id, parent=build.grant.run)
            assert learning.resolve(ref).basis == "verification"
            assert Learning(session, project).resolve(ref).basis == "native"
            learning.project_lessons()
            assert any(
                entry["item"]["category"] == "completed_work" for entry in learning.list_memory()
            )
            reopened = learning.reconstruct(Reference(kind="build", id=build.grant.run))
            assert any(event.get("authenticated") for event in reopened["timeline"])
        with pg_engine.connect() as connection:
            assert connection.scalar(select(text("count(*)")).select_from(RECEIPTS)) == 1
        assert store.get(project, build.grant.run).status == "ready_for_verification"
        with pytest.raises(ToolError, match="VERIFICATION_NOT_FOUND"):
            journal.get(uuid4(), state.run, state.id)
        if os.environ.get("BUILDLENS_TEST_NATIVE_RUNTIME"):
            prepared = client.post(
                build_path + "/verification/prepare",
                headers=headers,
                json={
                    "checks": [
                        {
                            "id": "public-cli-result",
                            "obligation": obligation.id,
                            "kind": "stdout",
                            "application_interface": True,
                            "job": {
                                "recipe": "python_script",
                                "target": "service.py",
                                "stdin": "request\n",
                                "seconds": 15,
                            },
                            "expected_stdout": "2\n",
                        }
                    ],
                    "reviewed_changed_paths": ["service.py"],
                    "material_impact_resolved": True,
                    "impact_review": (
                        "Fixture has one standalone public CLI entry point and no external "
                        "consumers; review covers the exact changed file and encoded result."
                    ),
                },
            )
            assert prepared.status_code == 200, prepared.text
            verified = prepared.json()["state"]
            from buildlens.domain.build_verification_session import VerificationSession
            from buildlens.infrastructure.build_native_verification import NativeVerification
            from buildlens.infrastructure.build_runtime import load_runtime

            native_vm = load_runtime(Path(os.environ["BUILDLENS_TEST_NATIVE_RUNTIME"]))
            native_key = HostReceiptKey(Path(os.environ["BUILDLENS_TEST_NATIVE_RUNTIME"]) / "keys")
            native_auth = ReceiptVerifier({native_key.key_id: native_key.public_key})
            engine = VerificationEngine(
                builds,
                journal,
                NativeVerification(builds, native_vm, native_key),
                native_auth.authenticate,
                lambda _: True,
            )
            state = VerificationSession.model_validate(verified)
            verified = asyncio.run(graph_verification()).model_dump(mode="json")
            assert verified["report"]["status"] == "verified"
            preview = client.get(
                build_path + "/application/preview/" + verified["id"], headers=headers
            )
            assert preview.status_code == 200, preview.text
            current = client.get(build_path, headers=headers).json()
            execution = str(uuid4())
            result = client.post(
                build_path + "/application",
                headers=headers,
                json={
                    "generation": current["generation"],
                    "request": execution,
                    "verification": verified["id"],
                    "confirmation": preview.json()["confirmation"],
                    "quiescent": True,
                },
            )
            assert result.status_code == 200, result.text
            assert result.json()["status"] == "applied_under_quiescence"
            assert (source / "service.py").read_bytes() != original
            assert (Path(result.json()["retained_versions"]) / "version-0").read_bytes() == original
            assert (
                client.get(build_path + "/application/" + execution, headers=headers).status_code
                == 200
            )
