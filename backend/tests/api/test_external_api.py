from __future__ import annotations

import secrets
from uuid import uuid4

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from buildlens.api.build_sessions import COOKIE
from buildlens.api.main import create_app
from buildlens.api.trace_capture import PRIVATE_PREFIXES
from buildlens.cli.main import app as cli_app
from buildlens.core.config import Settings


def _settings(
    *, external: bool = True, build: bool = False, observability: bool = True
) -> tuple[Settings, str]:
    token = secrets.token_urlsafe(32)
    return (
        Settings(
            environment="test",
            external_connections_enabled=external,
            external_secret_store="test",
            build_enabled=build,
            knowledge_enabled=False,
            observability_enabled=observability,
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
    code = pair.json()["code"]
    act = client.post(
        "/api/v1/build-sessions/activate",
        headers={"Origin": "http://localhost:5173", "Content-Type": "application/json"},
        json={"code": code},
    )
    assert act.status_code == 200, act.text
    return str(act.json()["csrf"])


def test_g_only_pairing_opens_session_and_g_not_build_routes() -> None:
    settings, token = _settings(external=True, build=False)
    app = create_app(settings)
    project = str(uuid4())
    with TestClient(app) as client:
        csrf = _pair_and_activate(client, token, project)
        assert csrf
        status = client.get(
            f"/api/v1/projects/{project}/integrations/status",
            headers={"Origin": "http://localhost:5173"},
        )
        assert status.status_code == 200
        assert status.headers.get("cache-control") == "no-store"
        body = status.json()
        assert body["operator_trust"] == "local_operator_is_project_owner"
        assert body["connections_enabled"] is True
        # Build route MUST remain disabled (503 BUILD_DISABLED).
        build_resp = client.get(
            f"/api/v1/projects/{project}/builds/{uuid4()}",
            headers={"Origin": "http://localhost:5173"},
        )
        assert build_resp.status_code == 503
        assert build_resp.json()["detail"]["code"] == "BUILD_DISABLED"


def test_terminal_only_endpoints_reject_paired_browser_with_confirmation_digest() -> None:
    settings, token = _settings(external=True)
    app = create_app(settings)
    project = str(uuid4())
    with TestClient(app) as client:
        csrf = _pair_and_activate(client, token, project)
        headers = {
            "Origin": "http://localhost:5173",
            "X-Build-Csrf": csrf,
            "Content-Type": "application/json",
        }
        create_payload = {
            "request_id": str(uuid4()),
            "provider": "github",
            "origin": "https://api.github.com",
            "resource": "https://api.github.com/repos/octo/repo",
            "tenant": "octo",
            "scopes": ["repo:read"],
        }
        resp = client.post(
            f"/api/v1/projects/{project}/connections",
            headers=headers,
            json=create_payload,
        )
        assert resp.status_code == 403
        assert resp.headers.get("cache-control") == "no-store"
        detail = resp.json()["detail"]
        assert detail["code"] == "EXTERNAL_TERMINAL_AUTH_REQUIRED"
        assert isinstance(detail["confirmation_digest"], str)
        assert len(detail["confirmation_digest"]) == 64

        # Sending BOTH bearer token AND browser cookie MUST be rejected.
        both = client.post(
            f"/api/v1/projects/{project}/connections",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            json=create_payload,
        )
        assert both.status_code == 403
        assert both.json()["detail"]["code"] == "EXTERNAL_TERMINAL_AUTH_REQUIRED"

        # Sending Origin header with terminal bearer MUST be rejected.
        client.cookies.clear()
        with_origin = client.post(
            f"/api/v1/projects/{project}/connections",
            headers={
                "Authorization": f"Bearer {token}",
                "Origin": "http://localhost:5173",
                "Content-Type": "application/json",
            },
            json=create_payload,
        )
        assert with_origin.status_code == 403

        # Catalog review and CI approve are also terminal-only.
        _pair_and_activate(client, token, project)
        cat_resp = client.post(
            f"/api/v1/projects/{project}/connections/{uuid4()}/catalog/review",
            headers={
                "Origin": "http://localhost:5173",
                "X-Build-Csrf": client.get("/api/v1/build-sessions/current").json()["csrf"],
                "Content-Type": "application/json",
            },
            json={
                "request_id": str(uuid4()),
                "expected_revision": 1,
                "decisions": [
                    {
                        "entry": str(uuid4()),
                        "entry_digest": "a" * 64,
                        "decision": "approved",
                    }
                ],
            },
        )
        assert cat_resp.status_code == 403
        assert "confirmation_digest" in cat_resp.json()["detail"]


def test_no_store_on_errors_and_json_only_mutations() -> None:
    settings, _ = _settings(external=False)
    app = create_app(settings)
    project = str(uuid4())
    with TestClient(app) as client:
        # Disabled -> 503 with no-store.
        r1 = client.get(f"/api/v1/projects/{project}/connections")
        assert r1.status_code == 503
        assert r1.headers.get("cache-control") == "no-store"
        # Non-JSON mutation -> 415 with no-store.
        r2 = client.post(
            f"/api/v1/projects/{project}/connections",
            headers={"Content-Type": "text/plain"},
            content="not json",
        )
        assert r2.status_code == 415
        assert r2.headers.get("cache-control") == "no-store"
        # Disallowed origin -> 403 with no-store.
        r3 = client.post(
            f"/api/v1/projects/{project}/connections",
            headers={"Origin": "https://evil.example", "Content-Type": "application/json"},
            json={},
        )
        assert r3.status_code == 403
        assert r3.headers.get("cache-control") == "no-store"


def test_trace_capture_excludes_all_g_private_prefixes() -> None:
    for prefix in (
        "integrations",
        "connections",
        "external",
        "ci-profiles",
        "skills",
        "skill-runs",
        "reviews",
        "review-policies",
    ):
        assert prefix in PRIVATE_PREFIXES
    settings, token = _settings(external=True, observability=True)
    app = create_app(settings)
    project = str(uuid4())
    with TestClient(app) as client:
        csrf = _pair_and_activate(client, token, project)
        resp = client.post(
            f"/api/v1/projects/{project}/connections",
            headers={
                "Origin": "http://localhost:5173",
                "X-Build-Csrf": csrf,
                "Content-Type": "application/json",
            },
            json={
                "request_id": str(uuid4()),
                "provider": "github",
                "origin": "https://api.github.com",
                "resource": "https://api.github.com/repos/octo/repo",
                "tenant": "octo",
                "scopes": ["repo:read"],
            },
        )
        assert resp.status_code == 403
        assert "x-buildlens-trace-id" not in resp.headers
        assert COOKIE in client.cookies


def test_cli_integrations_registered_without_blanket_yes() -> None:
    runner = CliRunner()
    res = runner.invoke(cli_app, ["integrations", "--help"])
    assert res.exit_code == 0
    assert "approve" in res.output
    approve_help = runner.invoke(cli_app, ["integrations", "approve", "--help"])
    assert approve_help.exit_code == 0
    assert "--yes" not in approve_help.output
