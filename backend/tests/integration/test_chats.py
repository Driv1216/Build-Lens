"""Saved conversations keep messages and point at records. They never start or approve work."""

from collections.abc import Iterator
from random import Random
from string import ascii_letters, digits
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from buildlens.api.main import create_app

pytestmark = pytest.mark.integration
# Made at run time, so no credential-shaped text is stored in the repository.
SECRET = "".join(Random(7).choices(ascii_letters + digits, k=40))


@pytest.fixture
def api(pg_engine: Engine) -> Iterator[TestClient]:
    with TestClient(create_app()) as client:
        yield client


@pytest.fixture
def project(api: TestClient, tmp_path: Any) -> str:
    made = api.post("/api/v1/projects", json={"name": "Orders", "root_path": str(tmp_path)})
    assert made.status_code == 201, made.text
    return str(made.json()["id"])


def _say(api: TestClient, project: str, **values: Any) -> Any:
    body = {
        "chat": str(uuid4()),
        "turn": str(uuid4()),
        "message": "Why do some orders fail?",
        "kind": "investigation",
        **values,
    }
    return body, api.post(f"/api/v1/projects/{project}/chats", json=body)


def test_a_conversation_keeps_its_messages_in_order_and_points_at_records(
    api: TestClient, project: str
) -> None:
    root = f"/api/v1/projects/{project}/chats"
    first, saved = _say(api, project)
    assert saved.status_code == 200, saved.text
    assert saved.json()["title"] == "Why do some orders fail?"
    # Repeating a request that was answered but not received changes nothing.
    assert api.post(root, json=first).json()["turns"] == saved.json()["turns"]

    plan = str(uuid4())
    _, second = _say(
        api, project, chat=first["chat"], message="Fix it", kind="plan", mode="plan", record=plan
    )
    assert [item["message"] for item in second.json()["turns"]] == [first["message"], "Fix it"]

    run = str(uuid4())
    turn = f"{root}/{first['chat']}/turns/{first['turn']}/result"
    assert api.post(turn, json={"record": run}).json()["record"] == run
    refused = api.post(turn, json={"record": str(uuid4())})
    assert (refused.status_code, refused.json()["detail"]["code"]) == (409, "CHAT_RECORD_CONFLICT")

    listed = api.get(root).json()
    assert [item["turns"] for item in listed] == [
        [{"kind": "investigation", "record": run}, {"kind": "plan", "record": plan}]
    ]


def test_long_titles_are_cut_and_renaming_and_deleting_touch_only_the_conversation(
    api: TestClient, project: str
) -> None:
    root = f"/api/v1/projects/{project}/chats"
    body, saved = _say(api, project, message="word " * 40)
    assert len(saved.json()["title"]) <= 80
    named = api.post(f"{root}/{body['chat']}/rename", json={"title": "  Failed   orders "})
    assert named.json()["title"] == "Failed orders"
    assert api.post(f"{root}/{body['chat']}/rename", json={"title": "   "}).status_code == 422
    assert api.post(f"{root}/{body['chat']}/delete", json={}).status_code == 200
    assert api.get(root).json() == []
    assert api.get(f"{root}/{body['chat']}").status_code == 404


def test_another_project_cannot_read_or_change_a_conversation(
    api: TestClient, project: str, tmp_path: Any
) -> None:
    other = tmp_path / "other"
    other.mkdir()
    made = api.post("/api/v1/projects", json={"name": "Other", "root_path": str(other)}).json()
    body, _ = _say(api, project)
    root = f"/api/v1/projects/{made['id']}/chats/{body['chat']}"
    assert api.get(root).status_code == 404
    assert api.post(f"{root}/delete", json={}).status_code == 404
    assert _say(api, str(uuid4()))[1].status_code == 404


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ({"message": "   "}, 422),
        ({"kind": "shell"}, 422),
        ({"record": "../secrets"}, 422),
        ({"kind": "ask", "detail": {"answer": "made up"}}, 422),
        ({"message": f"use AWS_SECRET_ACCESS_KEY={SECRET}"}, 403),
    ],
)
def test_unusable_messages_are_refused_and_nothing_is_kept(
    api: TestClient, project: str, change: dict[str, Any], status: int
) -> None:
    refused = _say(api, project, **change)[1]
    assert refused.status_code == status, refused.text
    assert api.get(f"/api/v1/projects/{project}/chats").json() == []


def test_an_answer_is_kept_only_in_the_ask_format(api: TestClient, project: str) -> None:
    body, _ = _say(api, project, kind="ask")
    turn = f"/api/v1/projects/{project}/chats/{body['chat']}/turns/{body['turn']}/result"
    refused = api.post(turn, json={"detail": {"answer": "made up"}})
    assert (refused.status_code, refused.json()["detail"]["code"]) == (422, "CHAT_ANSWER_INVALID")
