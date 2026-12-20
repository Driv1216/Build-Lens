from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from buildlens.api.main import create_app
from buildlens.application.build_sessions import BuildSessions
from buildlens.application.tools import ToolError
from buildlens.core.config import Settings


def test_pairing_is_single_use_project_scoped_and_requires_csrf() -> None:
    sessions = BuildSessions()
    project = uuid4()
    code = sessions.issue(project)
    token, session = sessions.activate(code)
    assert sessions.authorize(token, project=project) == session
    with pytest.raises(ToolError, match="EXPIRED_OR_USED"):
        sessions.activate(code)
    with pytest.raises(ToolError, match="SESSION_REQUIRED"):
        sessions.authorize(token, project=uuid4())
    with pytest.raises(ToolError, match="CSRF_REQUIRED"):
        sessions.authorize(token, project=project, mutation=True)
    assert sessions.authorize(token, csrf=session.csrf, mutation=True) == session
    sessions.revoke(token, session.csrf)
    with pytest.raises(ToolError, match="SESSION_REQUIRED"):
        sessions.authorize(token)


def test_browser_pairing_sets_http_only_cookie_and_rejects_cross_origin(tmp_path: Path) -> None:
    app = create_app(
        Settings(
            database_url="postgresql+psycopg://test@127.0.0.1:1/test",
            build_enabled=True,
            build_operator_token=SecretStr("a" * 48),
            build_workspace_root=str(tmp_path),
        )
    )
    base = "/api/v1/build-sessions"
    with TestClient(app) as client:
        project = uuid4()
        response = client.post(
            base + "/pair",
            json={"project": str(project)},
            headers={"Authorization": "Bearer " + "a" * 48},
        )
        assert response.status_code == 200
        code = response.json()["code"]
        headers = {"Origin": "http://localhost:5173", "Sec-Fetch-Site": "same-origin"}
        rejected = client.post(
            base + "/activate", json={"code": code}, headers={"Origin": "http://malicious.invalid"}
        )
        assert rejected.status_code == 403
        activated = client.post(base + "/activate", json={"code": code}, headers=headers)
        assert activated.status_code == 200, activated.text
        cookie = activated.headers["set-cookie"]
        assert "HttpOnly" in cookie and "SameSite=strict" in cookie
        assert activated.headers["Cache-Control"] == "no-store"
        csrf = activated.json()["csrf"]
        assert client.get(base + "/current", headers=headers).json()["project"] == str(project)
        assert client.post(base + "/revoke", json={}, headers=headers).status_code == 403
        assert (
            client.post(
                base + "/revoke", json={}, headers={**headers, "X-Build-CSRF": csrf}
            ).status_code
            == 200
        )
        assert client.get(base + "/current", headers=headers).status_code == 401
