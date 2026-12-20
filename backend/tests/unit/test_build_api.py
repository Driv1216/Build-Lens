from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from pydantic import SecretStr

from buildlens.api.main import create_app
from buildlens.core.config import Settings


def test_build_controls_require_explicit_enablement_and_operator(tmp_path: Path) -> None:
    url = "postgresql+psycopg://test@127.0.0.1:1/test"
    path = f"/api/v1/projects/{uuid4()}/builds/{uuid4()}"
    with TestClient(create_app(Settings(database_url=url))) as client:
        assert client.get(path).json()["detail"]["code"] == "BUILD_DISABLED"
    settings = Settings(
        database_url=url,
        build_enabled=True,
        build_operator_token=SecretStr("a" * 48),
        build_workspace_root=str(tmp_path),
    )
    with TestClient(create_app(settings)) as client:
        assert client.get(path).status_code == 401
        authenticated = {"Authorization": "Bearer " + "a" * 48}
        response = client.get(path, headers={**authenticated, "Origin": "http://localhost:5173"})
        assert response.status_code == 403
        assert response.json()["detail"]["code"] == "BUILD_TERMINAL_SESSION_REQUIRED"
        assert client.post(path + "/cancel", content="{}", headers=authenticated).status_code == 415
