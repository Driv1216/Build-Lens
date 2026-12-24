"""Strict mode demands a credential on every route; the default leaves the API unchanged."""

from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from buildlens.api.http_policy import OPERATOR_COOKIE, UNPAIRED
from buildlens.api.main import create_app
from buildlens.application.build_sessions import Session
from buildlens.core.config import Settings

TOKEN = "operator-" * 5
BEARER = {"authorization": f"Bearer {TOKEN}"}
METHODS = ("get", "post", "put", "patch", "delete")


def settings(**values: Any) -> Settings:
    return Settings(
        _env_file=None,
        database_url="postgresql+psycopg://test@127.0.0.1:1/test",
        **values,
    )


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = create_app(settings(api_pairing_required=True, build_operator_token=TOKEN))
    with TestClient(app, raise_server_exceptions=False) as value:
        yield value


def paired(client: TestClient, project: UUID) -> tuple[dict[str, str], Session]:
    sessions = client.app.state.build_sessions
    token, session = sessions.activate(sessions.issue(project))
    return {"cookie": f"{OPERATOR_COOKIE}={token}"}, session


def operations(client: TestClient) -> list[tuple[str, str]]:
    paths = client.app.openapi()["paths"]
    return [
        (method, path) for path, found in paths.items() for method in METHODS if method in found
    ]


def concrete(path: str, project: UUID) -> str:
    for name in ("{project_id}", "{project}"):
        path = path.replace(name, str(project))
    while "{" in path:
        before, _, rest = path.partition("{")
        path = before + str(uuid4()) + rest.partition("}")[2]
    return path


def test_every_route_refuses_an_unpaired_caller(client: TestClient) -> None:
    project, exempt = uuid4(), set()
    checked = 0
    for method, template in operations(client):
        path = concrete(template, project)
        json: dict[str, str] | None = None if method == "get" else {}
        plain = client.request(method, path, json=json)
        if (method.upper(), template) in UNPAIRED:
            exempt.add((method.upper(), template))
            assert b"API_PAIRING_REQUIRED" not in plain.content
            continue
        checked += 1
        cases: tuple[dict[str, str], ...] = (
            {},
            {"authorization": "Bearer " + "x" * 45},
            {"authorization": "Basic " + TOKEN},
            {"cookie": f"{OPERATOR_COOKIE}=unknown"},
            {"origin": "http://127.0.0.1:5173", "sec-fetch-site": "same-origin"},
        )
        for headers in cases:
            response = client.request(method, path, json=json, headers=headers)
            assert response.status_code == 401, (method, path, headers)
            assert response.json()["detail"]["code"] == "API_PAIRING_REQUIRED"
            assert response.headers["cache-control"] == "no-store"
    assert checked > 200
    assert exempt == UNPAIRED


def test_undocumented_paths_are_refused_too(client: TestClient) -> None:
    for path in ("/openapi.json", "/docs", "/api/v1/unknown", "/", "/api/v1/health/"):
        assert client.get(path, follow_redirects=False).status_code == 401, path


def test_the_operator_credential_reaches_every_route(client: TestClient) -> None:
    for method, template in operations(client):
        json: dict[str, str] | None = None if method == "get" else {}
        response = client.request(method, concrete(template, uuid4()), json=json, headers=BEARER)
        assert b"API_PAIRING_REQUIRED" not in response.content, template
    assert client.get("/api/v1/reranker", headers=BEARER).status_code == 200


def test_a_session_reaches_only_its_project_and_needs_csrf(client: TestClient) -> None:
    project, other = uuid4(), uuid4()
    cookie, session = paired(client, project)

    def code(method: str, path: str, **headers: str) -> object:
        json: dict[str, str] | None = None if method == "get" else {}
        response = client.request(method, path, json=json, headers={**cookie, **headers})
        detail = response.json().get("detail")
        return detail.get("code") if isinstance(detail, dict) else response.status_code

    assert client.get("/api/v1/reranker", headers=cookie).status_code == 200
    snapshot = f"/snapshots/{uuid4()}"
    # Every spelling the route's UUID converter accepts names the same project.
    for spelling in (str(other), other.hex, "urn:uuid:" + str(other), "{" + str(other) + "}"):
        assert code("get", f"/api/v1/projects/{spelling}{snapshot}") == "API_PAIRING_REQUIRED"
    assert code("get", "/api/v1/projects/not-a-uuid/snapshots") == "API_PAIRING_REQUIRED"
    allowed = code("get", f"/api/v1/projects/{project}{snapshot}")
    assert allowed not in {"API_PAIRING_REQUIRED", 401}

    ask = f"/api/v1/projects/{project}{snapshot}/ask"
    assert code("post", ask) == "BUILD_CSRF_REQUIRED"
    assert code("post", ask, **{"x-build-csrf": "wrong"}) == "BUILD_CSRF_REQUIRED"
    assert code("post", ask, **{"x-build-csrf": session.csrf}) not in {
        "BUILD_CSRF_REQUIRED",
        "API_PAIRING_REQUIRED",
    }


def test_a_browser_can_pair_with_no_other_feature_enabled(client: TestClient) -> None:
    project = uuid4()
    refused = client.post("/api/v1/build-sessions/pair", json={"project": str(project)})
    assert refused.status_code == 401
    issued = client.post(
        "/api/v1/build-sessions/pair", json={"project": str(project)}, headers=BEARER
    )
    assert issued.status_code == 200
    activated = client.post("/api/v1/build-sessions/activate", json={"code": issued.json()["code"]})
    assert activated.status_code == 200
    assert client.get("/api/v1/build-sessions/current").json()["project"] == str(project)
    assert client.get("/api/v1/generation").status_code == 200


def test_the_default_does_not_require_pairing() -> None:
    assert settings().api_pairing_required is False
    with TestClient(create_app(settings()), raise_server_exceptions=False) as value:
        assert value.get("/api/v1/reranker").status_code == 200
        assert value.get("/openapi.json").status_code == 200


@pytest.mark.parametrize("token", [None, "short"])
def test_strict_mode_without_a_strong_token_does_not_start(token: str | None) -> None:
    with pytest.raises(ValidationError, match="operator token"):
        settings(api_pairing_required=True, build_operator_token=token)
