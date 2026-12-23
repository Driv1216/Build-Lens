"""Real PostgreSQL + graph + sealed VM journey; deterministic engineering qualification."""

import asyncio
import base64
import json
import os
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from pydantic import SecretStr

from buildlens.api.main import create_app
from buildlens.core.config import Settings
from buildlens.domain.runtime_exploration import (
    BrowserAction,
    BrowserExploration,
    BrowserPrediction,
    BrowserProbe,
    BrowserTraffic,
)
from buildlens.domain.source import digest
from buildlens.infrastructure.build_runtime import load_runtime
from buildlens.infrastructure.runtime_checkpoints import setup
from tests.integration.test_frozen_browser_workflow import representative_job
from tests.semantic_support import CatalogStack

pytestmark = pytest.mark.integration


@pytest.fixture
def scoped_saver(pg_engine: Any) -> Any:
    owner = pg_engine.url.set(drivername="postgresql").render_as_string(hide_password=False)
    role = "adaptive_saver_" + uuid4().hex
    with psycopg.connect(owner, autocommit=True) as connection:
        connection.execute(
            sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT").format(
                sql.Identifier(role)
            )
        )
    try:
        asyncio.run(setup(owner, role))
        yield pg_engine.url.set(drivername="postgresql", username=role).render_as_string(
            hide_password=False
        )
    finally:
        with psycopg.connect(owner, autocommit=True) as connection:
            connection.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
            connection.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def test_real_adaptive_graph_capture_localization_and_bounded_variants(
    pg_engine: Any, tmp_path: Path, scoped_saver: str
) -> None:
    configured, template = (
        os.getenv("BUILDLENS_TEST_SERVICE_RUNTIME"),
        os.getenv("BUILDLENS_TEST_SERVICE_SOURCE"),
    )
    if not configured or not template:
        pytest.skip("Requires the newly qualified native image and exact template source")
    assert configured is not None and template is not None
    source, private = tmp_path / "source", tmp_path / "private"
    shutil.copytree(template, source)
    target = source / "frontend/src/components/Items/columns.tsx"
    original = target.read_bytes()
    assert original.count(b"{row.original.title}") == 1
    target.write_bytes(
        original.replace(b"{row.original.title}", b"{row.original.title.toLowerCase()}")
    )
    subprocess.run(["/usr/bin/git", "init", "-q", str(source)], check=True)
    private.mkdir(mode=0o700)
    stack = CatalogStack(pg_engine, source)
    snapshot = stack.prepared()
    settings = Settings(
        database_url=pg_engine.url.render_as_string(hide_password=False),
        build_enabled=True,
        build_operator_token=SecretStr("q" * 48),
        build_workspace_root=str(private),
        build_runtime_root=configured,
        build_operation_timeout_seconds=150,
        runtime_enabled=True,
        runtime_database_url=SecretStr(scoped_saver),
        runtime_invocation_seconds=150,
    )
    token = {"Authorization": "Bearer " + "q" * 48}
    root = f"/api/v1/projects/{stack.project.id}"
    with TestClient(create_app(settings)) as client:

        def post(path: str, body: dict[str, Any], headers: dict[str, str] | None = None) -> Any:
            response = client.post(path, json=body, headers=headers or token)
            assert response.status_code == 200, response.text
            return response.json()

        plan = post(
            root + "/plans",
            {
                "intent": {
                    "snapshot_id": str(snapshot.id),
                    "objective": "Preserve submitted item title and description",
                }
            },
        )["id"]
        path = root + "/plans/" + plan
        post(path + "/prepare", {})
        post(
            path + "/draft",
            {
                "recommended": "repair",
                "strategies": [
                    {
                        "id": "repair",
                        "title": "Repair title rendering",
                        "rationale": "Preserve submitted values",
                        "tasks": [
                            {"id": "render", "title": "Repair rendering", "phase": "implementation"}
                        ],
                    }
                ],
            },
        )
        published = post(path + "/publish", {})
        revision_path = path + "/revisions/" + published["revision"]["id"]
        report = post(revision_path + "/review", {"strategy": "repair"})
        post(
            revision_path + "/approve",
            {"strategy": "repair", "decision": {"review": report["review"]}},
        )
        from buildlens.domain.build_budget import STANDARD
        from buildlens.domain.build_run import BuildGrant

        grant = post(
            root + "/builds/preview",
            {
                "plan": plan,
                "revision": published["revision"]["id"],
                "revision_digest": published["digest"],
                "strategy": "repair",
                "scope": {
                    "paths": ["frontend/src/components/Items/columns.tsx"],
                    "effects": ["replace"],
                },
                "budget": STANDARD.model_dump(mode="json"),
            },
        )
        build = post(root + "/builds", grant)
        run = build["grant"]["run"]
        build_path = root + "/builds/" + run
        build = post(
            build_path + "/approve",
            {
                "generation": build["generation"],
                "request": str(uuid4()),
                "confirmation": BuildGrant.model_validate(grant).fingerprint,
            },
        )
        parent = post(
            root + "/investigations",
            {
                "intent": {
                    "snapshot_id": str(snapshot.id),
                    "question": "Why does the saved item title become lowercase?",
                    "profile": "standard",
                },
                "request_id": str(uuid4()),
            },
        )
        base = representative_job()
        expected = {
            "status": 200,
            "rows": [{"title": "Frozen scenario item", "description": "Frozen scoped value"}],
        }
        policy = BrowserExploration(
            expires_at=datetime.now(UTC) + timedelta(minutes=15),
            max_probes=2,
            probes=(
                BrowserProbe(
                    action=BrowserAction(id="direct", kind="http", value="/api/v1/items/"),
                    predictions=(
                        BrowserPrediction(
                            hypothesis="server", value=digest({"status": 200, "rows": []})
                        ),
                        BrowserPrediction(hypothesis="view", value=digest(expected)),
                    ),
                ),
                BrowserProbe(action=BrowserAction(id="console", kind="console")),
            ),
        )
        scenario = base.scenario.model_copy(
            update={
                "exploration": policy,
                "capture": True,
                "observation_mode": "fastapi_boundary.v1",
                "traffic": (
                    *base.scenario.traffic,
                    BrowserTraffic(
                        path="/api/v1/items/",
                        method="GET",
                        body_digest=sha256(b"").hexdigest(),
                        authenticated=True,
                    ),
                ),
            }
        )
        job = base.model_copy(update={"scenario": scenario})
        workflows = root + "/runtime/workflows"
        workflow = post(
            workflows,
            {
                "generation": 0,
                "request": str(uuid4()),
                "spec": {
                    "definition": "investigation",
                    "native_run": parent["id"],
                    "revision": str(snapshot.id),
                    "exploration": {
                        "build_run": run,
                        "checkpoint": build["checkpoint"],
                        "environment": load_runtime(Path(configured)).environment,
                        "job": job.model_dump(mode="json"),
                    },
                },
            },
        )
        assert workflow["version"] == "runtime.v3"
        path = workflows + "/" + workflow["id"]
        workflow = post(
            path + "/advance", {"generation": workflow["generation"], "request": str(uuid4())}
        )
        assert workflow["pending_ref"] and workflow["status"] == "paused"
        preview = client.get(path + "/preview", headers=token)
        assert preview.status_code == 200, preview.text
        preview = preview.json()
        decision = post(
            path + "/decisions",
            {
                "generation": workflow["generation"],
                "request": str(uuid4()),
                "confirmation": preview["confirmation"],
            },
        )
        workflow = post(
            path + "/resume",
            {
                "generation": workflow["generation"],
                "request": str(uuid4()),
                "decision": decision["id"],
            },
        )
        assert workflow["status"] == "paused" and not workflow["pending_ref"]
        journal = client.get(path + "/journal", headers=token).json()
        build = client.get(build_path, headers=token).json()
        assert build["diagnostics"], (workflow, journal)
        execution = build["diagnostics"][-1]["id"]
        capture = client.get(build_path + "/diagnostics/" + execution, headers=token)
        assert capture.status_code == 200, capture.text
        capture = capture.json()
        observed = json.loads(base64.b64decode(capture["stdout"]))
        assert capture["vm_stopped"] and observed["completed_actions"][-2:] == ["direct", "console"]
        assert observed["surviving"] == ["view"]
        assert observed["values"]["visible"] == "frozen scenario item"
        assert observed["values"]["direct"] == expected
        image = client.get(build_path + "/diagnostics/" + execution + "/capture", headers=token)
        assert image.status_code == 200 and image.headers["content-type"] == "image/png", (
            image.text[:100]
        )
        assert (
            client.get(
                build_path.replace(str(stack.project.id), str(uuid4()))
                + "/diagnostics/"
                + execution
                + "/capture",
                headers=token,
            ).status_code
            == 404
        )
        bindings = [
            {
                "name": "title",
                "input_step": "title",
                "observed_step": "visible",
                "request_step": "save",
                "field": "title",
                "source_terms": ["title"],
            }
        ]
        localized = post(
            build_path + "/diagnostics/" + execution + "/localization", {"bindings": bindings}
        )
        properties = localized.get("properties", localized.get("runtime", {}).get("properties", []))
        assert properties and properties[0]["status"] == "observed_divergence", localized
        assert properties[0]["first_supported"] is True, localized
        assert properties[0]["attribution"] == "unresolved"
        frozen = client.get(build_path + "/diagnostics/" + execution + "/scenario", headers=token)
        assert frozen.status_code == 200, frozen.text
        assert frozen.json()["oracle"] is None
        assert "exploration" not in frozen.json()["job"]["scenario"]
        assert frozen.json()["job"]["scenario"].get("observation_mode", "standard") == "standard"
        # Remove one optional dead end on a fresh fixture; retain the same property failure.
        choice = {
            "generation": build["generation"],
            "request": str(uuid4()),
            "bindings": bindings,
            "optional": ["console"],
        }
        preview = post(build_path + "/diagnostics/" + execution + "/variants/preview", choice)
        minimized = post(
            build_path + "/diagnostics/" + execution + "/variants",
            choice | {"confirmation": preview["confirmation"]},
        )
        assert minimized["status"] == "same_failure_reproduced", minimized
        assert len(minimized["attempts"]) == 1 and minimized["kept"]
        assert target.read_bytes() != original  # All executions used sealed private inputs.
        assert build["checkpoint"] == client.get(build_path, headers=token).json()["checkpoint"]
        # Retain an engineering receipt; captures remain private in the native installation.
        packet = (
            Path(os.environ.get("BUILDLENS_CRITICAL_RECEIPTS", str(tmp_path)))
            / "adaptive-journey.json"
        )
        packet.parent.mkdir(parents=True, exist_ok=True)
        packet.write_text(
            json.dumps(
                {
                    "workflow": workflow["id"],
                    "investigator": parent["id"],
                    "build": run,
                    "execution": execution,
                    "environment": capture["scope"]["environment"],
                    "checkpoint": build["checkpoint"],
                    "journal_digest": digest(observed["journal"]),
                    "surviving": observed["surviving"],
                    "capture_sha256": sha256(image.content).hexdigest(),
                    "first_supported": properties[0]["first_supported"],
                    "attribution": "unresolved",
                    "minimization": minimized["attempts"],
                    "all_stopped": True,
                },
                indent=2,
            )
            + "\n"
        )
