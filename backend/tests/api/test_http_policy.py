from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from buildlens.api.main import create_app
from buildlens.core.config import Settings

MUTATIONS = {"post", "put", "patch", "delete"}


@pytest.fixture
def client() -> Iterator[TestClient]:
    settings = Settings(
        _env_file=None,
        database_url="postgresql+psycopg://test@127.0.0.1:1/test",
    )
    # No lifespan: the policy must refuse before any route dependency or database is touched.
    yield TestClient(create_app(settings), raise_server_exceptions=False)


def test_every_mutation_requires_json_and_a_local_origin(client: TestClient) -> None:
    checked = 0
    for path, operations in client.get("/openapi.json").json()["paths"].items():
        for method in MUTATIONS & operations.keys():
            checked += 1
            plain = client.request(
                method, path, content="{}", headers={"content-type": "text/plain"}
            )
            assert plain.status_code == 415, path
            assert plain.json()["detail"]["code"] == "JSON_REQUIRED"
            foreign = client.request(
                method, path, json={}, headers={"origin": "https://evil.example"}
            )
            assert foreign.status_code == 403, path
            for response in (plain, foreign):
                assert response.headers["cache-control"] == "no-store"
    assert checked > 100


def test_cross_site_reads_are_refused_and_responses_are_not_stored(client: TestClient) -> None:
    path = "/api/v1/health"
    assert client.get(path).headers["cache-control"] == "no-store"
    assert client.get(path, headers={"sec-fetch-site": "same-origin"}).status_code == 200
    refused = client.get(path, headers={"sec-fetch-site": "cross-site"})
    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "CROSS_SITE_NOT_ALLOWED"


def test_foreign_host_is_refused(client: TestClient) -> None:
    assert client.get("/api/v1/health", headers={"host": "evil.example"}).status_code == 400
