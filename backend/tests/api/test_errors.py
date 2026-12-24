"""Defects answer 500 with an incident id that the log explains without repeating any content."""

from __future__ import annotations

import ast
import json
import logging
from collections.abc import Callable, Iterator
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError, OperationalError, ProgrammingError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from buildlens.api import errors
from buildlens.api.main import create_app
from buildlens.application.errors import PrerequisiteError
from buildlens.core.config import Settings

ORIGIN = "http://localhost:5173"
SECRET = "def private_source(): return 'token'"


class Record(BaseModel):
    count: int


def _raise(error: Exception) -> Callable[[], None]:
    def run() -> None:
        raise error

    return run


def _state(kind: type[Any], state: str | None) -> Exception:
    error: Exception = kind(f"SELECT '{SECRET}'", {}, SimpleNamespace(sqlstate=state))
    return error


CASES: dict[str, tuple[Callable[[], Any], int, str, bool]] = {
    "plain-value": (_raise(ValueError(SECRET)), 500, "INTERNAL_ERROR", True),
    "builtin-value": (lambda: int(SECRET), 500, "INTERNAL_ERROR", True),
    "validation": (
        lambda: Record.model_validate({"count": SECRET}), 500, "INTERNAL_ERROR", True,
    ),
    "key": (_raise(KeyError(SECRET)), 500, "INTERNAL_ERROR", True),
    "prerequisite": (_raise(PrerequisiteError(SECRET)), 422, "PREREQUISITE_INVALID", False),
    "integrity": (
        lambda: _raise(_state(IntegrityError, "23505"))(), 500, "INTERNAL_ERROR", True,
    ),
    "lock": (lambda: _raise(_state(OperationalError, "55P03"))(), 503, "DATABASE_BUSY", False),
    "pool": (lambda: _raise(PoolTimeoutError(SECRET))(), 503, "DATABASE_BUSY", False),
    "statement": (
        lambda: _raise(_state(OperationalError, "57014"))(), 504, "DATABASE_TIMEOUT", True,
    ),
    "schema": (
        lambda: _raise(_state(ProgrammingError, "42P01"))(), 503, "DATABASE_SCHEMA_MISMATCH", True,
    ),
    "outage": (
        lambda: _raise(_state(OperationalError, None))(), 503, "PERSISTENCE_UNAVAILABLE", False,
    ),
}  # fmt: skip


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = create_app(Settings(database_url="postgresql+psycopg://test@127.0.0.1:1/test"))

    @app.get("/api/v1/probe/{name}")
    def probe(name: str) -> None:
        CASES[name][0]()

    @app.get("/api/v1/stream")
    def stream() -> StreamingResponse:
        def body() -> Iterator[bytes]:
            yield b"first"
            raise KeyError(SECRET)

        return StreamingResponse(body())

    # Server exceptions are raised by the client: an answered defect must not reach the server.
    yield TestClient(app)


@pytest.mark.parametrize("name", CASES)
def test_error_classification(
    name: str, client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    _, status, code, logged = CASES[name]
    with caplog.at_level(logging.DEBUG):
        response = client.get(
            f"/api/v1/probe/{name}?question=private-question", headers={"origin": ORIGIN}
        )
    detail = response.json()["detail"]
    assert (response.status_code, detail["code"]) == (status, code)
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["access-control-allow-origin"] == ORIGIN
    records = [item for item in caplog.records if item.name.startswith("buildlens")]
    assert len(records) == int(logged)
    assert ("incident_id" in detail) is logged
    assert "private" not in response.text + "".join(item.getMessage() for item in records)
    assert all(item.exc_info is None for item in records)
    if logged:
        entry = json.loads(records[0].getMessage())
        assert entry["incident_id"] == detail["incident_id"]
        assert entry["route"] == "/api/v1/probe/{name}"
        assert entry["type"] and entry["location"]


def test_an_interrupted_stream_is_logged_and_closed(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with pytest.raises(RuntimeError, match="Response interrupted; incident [0-9a-f]{32}") as error:
        client.get("/api/v1/stream")
    assert SECRET not in str(error.value)
    assert len([item for item in caplog.records if item.name == "buildlens.incidents"]) == 1


def test_a_failure_in_the_policy_layer_is_answered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("buildlens.api.http_policy.unpaired", _raise_for_request)
    app = create_app(Settings(database_url="postgresql+psycopg://test@127.0.0.1:1/test"))
    response = TestClient(app).get("/api/v1/health")
    assert response.status_code == 500
    assert response.json()["detail"]["code"] == "INTERNAL_ERROR"
    assert response.headers["cache-control"] == "no-store"


def _raise_for_request(_: object) -> None:
    raise KeyError(SECRET)


def test_legacy_rejections_still_raise_a_bare_value_error() -> None:
    """The list may only shrink: an entry whose function no longer needs it must be removed."""
    stale = []
    for module, function in errors._LEGACY_REJECTIONS:
        source = Path(str(import_module(module).__file__)).read_text(encoding="utf-8")
        owner, method = function.split(".")
        raising = any(
            isinstance(node, ast.Raise)
            and isinstance(node.exc, ast.Call)
            and isinstance(node.exc.func, ast.Name)
            and node.exc.func.id == "ValueError"
            for item in ast.parse(source).body
            if isinstance(item, ast.ClassDef) and item.name == owner
            for definition in item.body
            if isinstance(definition, ast.FunctionDef | ast.AsyncFunctionDef)
            and definition.name == method
            for node in ast.walk(definition)
        )
        if not raising:
            stale.append(f"{module}.{function}")
    assert not stale, f"remove from _LEGACY_REJECTIONS in api/errors.py: {sorted(stale)}"
    assert len(errors._LEGACY_REJECTIONS) <= 9
