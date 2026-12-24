from __future__ import annotations

import secrets
from uuid import uuid4

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from buildlens.api.main import create_app
from buildlens.cli.main import app as cli_app
from buildlens.core.config import Settings


def _settings(
    *, reviews: bool = True, external: bool = False, skills: bool = False
) -> tuple[Settings, str]:
    token = secrets.token_urlsafe(32)
    return (
        Settings(
            environment="test",
            reviews_enabled=reviews,
            external_connections_enabled=external,
            skills_enabled=skills,
            skill_imports_enabled=False,
            build_enabled=False,
            knowledge_enabled=False,
            observability_enabled=True,
            build_operator_token=token,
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


def test_reviews_only_pairing_stays_isolated_and_openapi_complete() -> None:
    settings, token = _settings(reviews=True, external=False, skills=False)
    app = create_app(settings)
    schema = app.openapi()
    review_paths = [p for p in schema["paths"] if "/reviews" in p or "/review-policies" in p]
    assert len(review_paths) == 19

    project = str(uuid4())
    with TestClient(app) as client:
        csrf = _pair_and_activate(client, token, project)
        assert csrf
        for disabled_path, expected_code in (
            (f"/api/v1/projects/{project}/connections", "EXTERNAL_DISABLED"),
            (f"/api/v1/projects/{project}/skills", "SKILLS_DISABLED"),
            (f"/api/v1/projects/{project}/builds/{uuid4()}", "BUILD_DISABLED"),
        ):
            resp = client.get(disabled_path)
            assert resp.status_code == 503
            assert resp.headers.get("cache-control") == "no-store"
            assert resp.json()["detail"]["code"] == expected_code


def test_policy_and_exception_activation_are_terminal_only() -> None:
    settings, token = _settings(reviews=True)
    app = create_app(settings)
    project = str(uuid4())
    policy_id = str(uuid4())
    exc_id = str(uuid4())
    with TestClient(app) as client:
        csrf = _pair_and_activate(client, token, project)
        headers = {
            "Origin": "http://localhost:5173",
            "X-Build-Csrf": csrf,
            "Content-Type": "application/json",
        }
        payload = {
            "request_id": str(uuid4()),
            "digest": "a" * 64,
            "expected_revision": 1,
        }
        for url in (
            f"/api/v1/projects/{project}/review-policies/{policy_id}/activate",
            f"/api/v1/projects/{project}/review-policies/exceptions/{exc_id}/activate",
        ):
            resp = client.post(url, headers=headers, json=payload)
            assert resp.status_code == 403
            assert resp.headers.get("cache-control") == "no-store"
            assert "x-buildlens-trace-id" not in resp.headers
            detail = resp.json()["detail"]
            assert detail["code"] == "REVIEW_TERMINAL_AUTH_REQUIRED"
            assert len(detail["confirmation_digest"]) == 64


def test_reviews_disabled_json_only_and_cli_no_yes() -> None:
    settings, token = _settings(reviews=False)
    app = create_app(settings)
    project = str(uuid4())
    with TestClient(app) as client:
        resp = client.get(f"/api/v1/projects/{project}/reviews")
        assert resp.status_code == 503
        assert resp.headers.get("cache-control") == "no-store"
        assert resp.json()["detail"]["code"] == "REVIEWS_DISABLED"

    enabled_settings, enabled_token = _settings(reviews=True)
    enabled_app = create_app(enabled_settings)
    with TestClient(enabled_app) as client:
        csrf = _pair_and_activate(client, enabled_token, project)
        bad_ct = client.post(
            f"/api/v1/projects/{project}/reviews",
            headers={
                "Origin": "http://localhost:5173",
                "X-Build-Csrf": csrf,
                "Content-Type": "text/plain",
            },
            content="not json",
        )
        assert bad_ct.status_code == 415
        assert bad_ct.headers.get("cache-control") == "no-store"

    runner = CliRunner()
    for args in (
        ["review", "policy", "activate", "--help"],
        ["review", "exception", "approve", "--help"],
    ):
        res = runner.invoke(cli_app, args)
        assert res.exit_code == 0, res.output
        assert "--yes" not in res.output


def test_review_create_exposes_advisory_limits_and_would_block() -> None:
    from unittest.mock import Mock, patch

    from tests.unit.test_reviews_correctness import CALL, FN, ORIGIN, PROJECT, REQUIRED, service

    store = Mock()
    store.stored_response.return_value = None
    store.active_policy.return_value = None
    store.insert_review.side_effect = lambda run, *args: run
    store.store_response.side_effect = lambda project, response: response
    svc = service({"app/a.py": FN, "use.py": CALL}, {"app/a.py": REQUIRED, "use.py": CALL}, store)
    settings, token = _settings()
    with (
        TestClient(create_app(settings)) as client,
        patch("buildlens.api.reviews_routes._service", return_value=svc),
    ):
        csrf = _pair_and_activate(client, token, str(PROJECT))
        response = client.post(
            f"/api/v1/projects/{PROJECT}/reviews",
            headers={"Origin": "http://localhost:5173", "X-Build-Csrf": csrf},
            json={"origin": ORIGIN.model_dump(mode="json"), "request_id": str(uuid4())},
        )
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        rec = response.json()["recommendation"]
        assert rec["enforcement"] == "advisory" and rec["clearance"] == "withheld"
        assert len(rec["would_block"]) == 1
        assert "PRECISION_NOT_MEASURED" in rec["limits"]
