"""Listing, explicit answers to failing evidence, and terminal application over HTTP."""

import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine

from buildlens.api import build_completion_routes
from buildlens.api.main import create_app
from buildlens.core.config import Settings
from tests.build_support import Stack, build_stack

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(sys.platform != "darwin", reason="APFS application contract"),
]
BEARER = {"Authorization": "Bearer " + "z" * 48}


@pytest.fixture
def stack(pg_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Stack:
    stack = build_stack(pg_engine, tmp_path)
    subprocess.run(["/usr/bin/git", "init", "-q", str(stack.source)], check=True)
    monkeypatch.setattr(build_completion_routes, "engine", lambda *_: stack.engine)
    return stack


@pytest.fixture
def client(stack: Stack, pg_engine: Engine):  # type: ignore[no-untyped-def]
    settings = Settings(
        database_url=pg_engine.url.render_as_string(hide_password=False),
        build_enabled=True,
        build_operator_token=SecretStr("z" * 48),
        build_workspace_root=str(stack.private),
    )
    with TestClient(create_app(settings)) as client:
        yield client


def implemented(client: TestClient, stack: Stack, root: str):  # type: ignore[no-untyped-def]
    state = stack.create()
    path = f"{root}/{state.grant.run}"
    task = state.tasks[0].id
    blob = stack.baseline.files["src/main.py"].fingerprint

    def edit(anchor: str):  # type: ignore[no-untyped-def]
        operation = {
            "effect": "replace_text",
            "path": "src/main.py",
            "expected_blob": blob,
            "old": anchor,
            "new": "x = 2",
        }
        batch = {
            "contract": "build-edit.v2",
            "checkpoint": state.checkpoint,
            "operations": [operation],
        }
        # A rejected edit is journaled, so the generation moves on while the Build stays ready.
        generation = stack.store.get(stack.project, state.grant.run).generation
        body = {"generation": generation, "request": str(uuid4()), "task": task}
        return client.post(path + "/edit", json={**body, "batch": batch}, headers=BEARER)

    refused = edit("absent")
    assert refused.status_code == 422
    assert refused.json()["detail"]["reason"] == "ANCHOR_MISSING"
    response = edit("x = 1")
    assert response.status_code == 200, response.text
    current = response.json()
    for item in current["tasks"]:
        body = {"generation": current["generation"], "request": str(uuid4()), "task": item["id"]}
        if item["status"] == "pending":
            body["no_change"] = {
                "rationale": "The single edit already covers this task.",
                "evidence": ["src/main.py"],
            }
        response = client.post(path + "/complete-task", json=body, headers=BEARER)
        assert response.status_code == 200, response.text
        current = response.json()
    assert current["status"] == "ready_for_verification"
    return path, stack.store.get(stack.project, state.grant.run)


def test_listing_is_scoped_paged_and_requires_the_operator(
    client: TestClient, stack: Stack
) -> None:
    root = f"/api/v1/projects/{stack.project}/builds"
    state = stack.create()
    assert client.get(root).status_code == 401
    page = client.get(root, params={"limit": 1}, headers=BEARER)
    assert page.headers["cache-control"] == "no-store"
    assert [item["id"] for item in page.json()["items"]] == [str(state.grant.run)]
    assert client.get(root, params={"limit": 51}, headers=BEARER).status_code == 422
    assert client.get(root, params={"cursor": "forged"}, headers=BEARER).status_code == 422
    path = f"{root}/{state.grant.run}"
    actions = client.get(path + "/next-actions", headers=BEARER).json()["actions"]
    assert actions[0]["action"] == "preview_agent"
    assert client.get(path + "/verifications", headers=BEARER).json() == {
        "items": [],
        "cursor": None,
    }
    missing = client.get(f"{root}/{uuid4()}/verifications", headers=BEARER)
    assert missing.json()["detail"]["code"] == "BUILD_NOT_FOUND"


def test_a_paired_browser_cannot_lift_default_protection(client: TestClient, stack: Stack) -> None:
    root = f"/api/v1/projects/{stack.project}/builds"
    scope = stack.grant.scope.model_copy(update={"unprotected": ("src/.envrc",)})
    grant = stack.grant.model_copy(update={"run": uuid4(), "scope": scope})
    pair = client.post(
        "/api/v1/build-sessions/pair", json={"project": str(stack.project)}, headers=BEARER
    )
    active = client.post("/api/v1/build-sessions/activate", json={"code": pair.json()["code"]})
    csrf = {"X-Build-CSRF": active.json()["csrf"]}
    refused = client.post(root, json=grant.model_dump(mode="json"), headers=csrf)
    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "BUILD_PROTECTED_PATHS_REQUIRE_TERMINAL"


def test_a_failing_session_must_be_explained_and_application_ends_the_run(
    client: TestClient, stack: Stack
) -> None:
    root = f"/api/v1/projects/{stack.project}/builds"
    path, build = implemented(client, stack, root)
    stack.runner.outcomes["check-0"] = ("violated", "regression")
    failed = stack.verified(build)
    stack.runner.outcomes.clear()
    passed = stack.verified(stack.store.get(stack.project, build.grant.run))
    assert passed.report is not None and passed.report.status == "verified"
    preview = path + f"/application/preview/{passed.id}"
    blocked = client.get(preview, headers=BEARER).json()
    receipt = str(failed.receipts[0].id)
    assert blocked["confirmation"] is None
    assert [(item["code"], item["receipt"]) for item in blocked["blockers"]] == [
        ("CONTRADICTING_RECEIPT_UNEXPLAINED", receipt)
    ]
    answers = {"explanations": {receipt: "The first run used a stale fixture database."}}
    unknown = {"explanations": {str(uuid4()): "This receipt does not exist anywhere."}}
    assert client.post(preview, json=unknown, headers=BEARER).status_code == 422
    accepted = client.post(preview, json=answers, headers=BEARER).json()
    assert accepted["blockers"] == []
    assert accepted["proposal"]["evidence"]["contradictions"][0]["receipt"] == receipt
    request = {
        "generation": stack.store.get(stack.project, build.grant.run).generation,
        "request": str(uuid4()),
        "verification": str(passed.id),
        "confirmation": accepted["confirmation"],
        "quiescent": True,
    }
    denied = client.post(path + "/application", json=request, headers=BEARER)
    assert denied.json()["detail"]["code"] == "CONTRADICTING_RECEIPT_UNEXPLAINED"
    applied = client.post(path + "/application", json={**request, **answers}, headers=BEARER)
    assert applied.status_code == 200, applied.text
    assert applied.json()["build"] == {"status": "applied"}
    assert (stack.source / "src/main.py").read_bytes() == b"x = 2\n"
    again = client.post(path + "/application", json={**request, **answers}, headers=BEARER)
    assert again.json() == applied.json()
    state = client.get(path, headers=BEARER).json()
    assert state["application"]["execution"] == request["request"]
    execution = path + f"/application/{request['request']}"
    refused = client.post(
        execution + "/recovery/preview", json={"action": "restore"}, headers=BEARER
    )
    assert refused.json()["detail"]["code"] == "APPLICATION_RECOVERY_NOT_REQUIRED"
    assert (
        client.post(
            f"{path}/cancel",
            json={"generation": state["generation"], "request": str(uuid4())},
            headers=BEARER,
        ).json()["detail"]["code"]
        == "BUILD_ALREADY_APPLIED"
    )


def test_partial_evidence_needs_explicit_acceptance_and_a_partial_change_can_be_undone(
    client: TestClient, stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    from buildlens.infrastructure import build_checkout

    root = f"/api/v1/projects/{stack.project}/builds"
    path, build = implemented(client, stack, root)
    stack.runner.outcomes["check-0"] = ("satisfied", "stable_pass")
    session = stack.verified(build)
    assert session.report is not None and session.report.status == "partially_verified"
    preview = path + f"/application/preview/{session.id}"
    blocked = client.get(preview, headers=BEARER).json()
    assert blocked["blockers"] == [{"code": "PARTIALLY_VERIFIED_REQUIRES_ACCEPTANCE"}]
    answers = {"accept_partially_verified": True}
    accepted = client.post(preview, json=answers, headers=BEARER).json()
    execution = uuid4()
    request = {
        "generation": stack.store.get(stack.project, build.grant.run).generation,
        "request": str(execution),
        "verification": str(session.id),
        "confirmation": accepted["confirmation"],
        "quiescent": True,
        **answers,
    }
    rename = build_checkout._rename

    def interrupted(*arguments: object) -> None:
        rename(*arguments)  # type: ignore[arg-type]
        raise OSError("scripted storage failure after the swap")

    monkeypatch.setattr(build_checkout, "_rename", interrupted)
    assert client.post(path + "/application", json=request, headers=BEARER).status_code == 503
    monkeypatch.setattr(build_checkout, "_rename", rename)
    base = path + f"/application/{execution}"
    assert client.get(base, headers=BEARER).json()["state"]["status"] == "recovery_required"
    choice = {"action": "restore"}
    shown = client.post(base + "/recovery/preview", json=choice, headers=BEARER).json()
    recovery = {
        **choice,
        "request": str(uuid4()),
        "confirmation": shown["confirmation"],
        "quiescent": True,
    }
    restored = client.post(base + "/recovery", json=recovery, headers=BEARER)
    assert restored.json()["status"] == "restored", restored.text
    assert restored.json()["build"] == {"status": "ready_for_verification"}
    assert client.post(base + "/recovery", json=recovery, headers=BEARER).json() == restored.json()
    assert (stack.source / "src/main.py").read_bytes() == b"x = 1\n"
