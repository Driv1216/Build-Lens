"""The snapshot list endpoint."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from buildlens.api.main import create_app
from buildlens.core.config import get_settings

pytestmark = pytest.mark.integration


def test_snapshots_page_newest_first_and_reject_foreign_cursors(
    pg_engine: Engine, tmp_path: Path
) -> None:
    (tmp_path / "a.py").write_text("x = 1\n")
    with TestClient(create_app(get_settings())) as client:
        body = {"name": "list", "root_path": str(tmp_path)}
        base = f"/api/v1/projects/{client.post('/api/v1/projects', json=body).json()['id']}"
        created = []
        for index in range(3):
            (tmp_path / "a.py").write_text(f"x = {index}\n")
            response = client.post(f"{base}/snapshots", json={})
            assert response.status_code == 201, response.text
            created.append(response.json()["id"])
        first = client.get(f"{base}/snapshots", params={"limit": 2}).json()
        rest = client.get(
            f"{base}/snapshots", params={"limit": 2, "cursor": first["next_cursor"]}
        ).json()
        assert [item["id"] for item in first["items"] + rest["items"]] == created[::-1]
        assert rest["next_cursor"] is None
        bad = client.get(f"{base}/snapshots", params={"cursor": "nonsense"})
        assert bad.status_code in {400, 422}
