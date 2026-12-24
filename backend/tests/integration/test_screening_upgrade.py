"""Content admitted by an older screening policy is unavailable until it is screened again."""

import string
from pathlib import Path
from random import Random

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from buildlens.api.main import create_app
from buildlens.core.config import Settings
from buildlens.domain import source
from buildlens.domain.secret_scan import SecretFinding

pytestmark = pytest.mark.integration


def _nothing(_: object) -> SecretFinding | None:
    return None


def test_a_policy_change_withholds_old_evidence_until_it_is_rebuilt(
    pg_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    alphabet = string.ascii_letters + string.digits
    secret = "".join(Random(3).choices(alphabet, k=40))
    (tmp_path / "orders.py").write_text(
        "class Orders:\n    def total(self):\n        return 'orders total'\n"
    )
    (tmp_path / "settings.json").write_text('{"orders": {"api_key": "' + secret + '"}}')
    app = create_app(Settings(database_url=pg_engine.url.render_as_string(hide_password=False)))
    with TestClient(app) as client:
        project = client.post(
            "/api/v1/projects", json={"name": "Screening", "root_path": str(tmp_path)}
        ).json()["id"]
        snapshot = client.post(f"/api/v1/projects/{project}/snapshots", json={}).json()["id"]
        scope = f"/api/v1/projects/{project}/snapshots/{snapshot}"
        question = {
            "retrieval_mode": "lexical",
            "ranking_policy": "retrieval_order",
            "query": "orders",
        }
        with monkeypatch.context() as older:
            older.setattr(source, "SCREENING_VERSION", "secret-screen.v2")
            older.setattr(source, "find_secret", _nothing)
            assert client.post(scope + "/structure", json={}).status_code == 200
            assert client.post(scope + "/processing", json={}).status_code == 200
            admitted = client.post(scope + "/context", json=question)
            assert secret in admitted.text

        withheld = client.post(scope + "/context", json=question)
        assert withheld.status_code == 409, withheld.text
        assert secret not in withheld.text
        assert client.get(scope + "/processing/chunks").status_code == 409

        assert client.post(scope + "/structure", json={}).status_code == 200
        rebuilt = client.post(scope + "/processing", json={})
        assert rebuilt.status_code == 200
        assert secret not in rebuilt.text
        current = client.post(scope + "/context", json=question)
        assert current.status_code == 200 and secret not in current.text
        names = {item["locator"]: item["qualified_name"] for item in current.json()["items"]}
        assert set(names) == {"orders.py"}
        assert any(name and name.startswith("Orders") for name in names.values())
