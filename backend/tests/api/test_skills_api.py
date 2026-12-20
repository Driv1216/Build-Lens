from __future__ import annotations

import secrets
from uuid import uuid4

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from buildlens.api.main import create_app
from buildlens.cli.main import app as cli_app
from buildlens.core.config import Settings


def _settings(*, skills: bool = True, external: bool = False) -> tuple[Settings, str]:
    token = secrets.token_urlsafe(32)
    return (
        Settings(
            environment="test",
            skills_enabled=skills,
            skill_imports_enabled=skills,
            external_connections_enabled=external,
            build_enabled=False,
            knowledge_enabled=False,
            observability_enabled=True,
            build_operator_token=token,  # type: ignore[arg-type]
        ),
        token,
    )


def _pair_and_activate(client: TestClient, token: str, project: str) -> str:
    pair = client.post(
        "/api/v1/build-sessions/pair",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json={"project": project},
    )
    assert pair.status_code == 200, pair.text
    act = client.post(
        "/api/v1/build-sessions/activate",
        headers={"Origin": "http://localhost:5173", "Content-Type": "application/json"},
        json={"code": pair.json()["code"]},
    )
    assert act.status_code == 200, act.text
    return str(act.json()["csrf"])


def test_skills_only_pairing_stays_isolated_from_build_and_external() -> None:
    settings, token = _settings(skills=True, external=False)
    app = create_app(settings)
    project = str(uuid4())
    with TestClient(app) as client:
        csrf = _pair_and_activate(client, token, project)
        assert csrf
        # Stage 35 external routes MUST stay disabled.
        ext = client.get(f"/api/v1/projects/{project}/connections")
        assert ext.status_code == 503
        assert ext.headers.get("cache-control") == "no-store"
        # Build routes MUST stay disabled.
        bld = client.get(f"/api/v1/projects/{project}/builds/{uuid4()}")
        assert bld.status_code == 503
        assert bld.json()["detail"]["code"] == "BUILD_DISABLED"


def test_trust_and_revoke_are_terminal_only_with_confirmation_digest() -> None:
    settings, token = _settings(skills=True, external=False)
    app = create_app(settings)
    project = str(uuid4())
    version_id = str(uuid4())
    with TestClient(app) as client:
        csrf = _pair_and_activate(client, token, project)
        headers = {
            "Origin": "http://localhost:5173",
            "X-Build-Csrf": csrf,
            "Content-Type": "application/json",
        }
        trust_resp = client.post(
            f"/api/v1/projects/{project}/skills/versions/{version_id}/trust",
            headers=headers,
            json={
                "request_id": str(uuid4()),
                "closure_digest": "a" * 64,
                "expected_revision": 1,
                "decision": "approved",
            },
        )
        assert trust_resp.status_code == 403
        assert trust_resp.headers.get("cache-control") == "no-store"
        assert "x-buildlens-trace-id" not in trust_resp.headers
        detail = trust_resp.json()["detail"]
        assert detail["code"] == "SKILL_TERMINAL_AUTH_REQUIRED"
        assert len(detail["confirmation_digest"]) == 64

        revoke_resp = client.post(
            f"/api/v1/projects/{project}/skills/versions/{version_id}/revoke",
            headers=headers,
            json={
                "request_id": str(uuid4()),
                "closure_digest": "a" * 64,
                "expected_revision": 1,
            },
        )
        assert revoke_resp.status_code == 403
        assert "confirmation_digest" in revoke_resp.json()["detail"]


def test_skills_disabled_returns_503_no_store_and_cli_has_no_yes() -> None:
    settings, _ = _settings(skills=False, external=False)
    app = create_app(settings)
    project = str(uuid4())
    with TestClient(app) as client:
        resp = client.get(f"/api/v1/projects/{project}/skills")
        assert resp.status_code == 503
        assert resp.headers.get("cache-control") == "no-store"
        assert resp.json()["detail"]["code"] == "SKILLS_DISABLED"

    runner = CliRunner()
    help_res = runner.invoke(cli_app, ["skills", "trust", "--help"])
    assert help_res.exit_code == 0
    assert "--yes" not in help_res.output
