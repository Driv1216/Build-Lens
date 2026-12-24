"""Operator commands send the exact reviewed request and show the server's refusal."""

import io
import json
from email.message import Message
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from uuid import uuid4

import pytest
from typer.testing import CliRunner

from buildlens.cli import build

PROJECT, RUN, OTHER = uuid4(), uuid4(), uuid4()


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any, float]]:
    calls: list[tuple[str, Any, float]] = []

    def endpoint(api: str, path: str, body: Any = None, seconds: float = 150) -> object:
        calls.append((path.removeprefix(f"/projects/{PROJECT}/builds"), body, seconds))
        return {}

    monkeypatch.setattr(build, "call_endpoint", endpoint)
    return calls


def run(*arguments: object) -> Any:
    return CliRunner().invoke(build.app, [str(item) for item in arguments])


def test_listing_recovery_policy_and_no_change_requests(
    sent: list[tuple[str, Any, float]], tmp_path: Path
) -> None:
    body, policy = tmp_path / "body.json", tmp_path / "policy.json"
    body.write_text(json.dumps({"checks": []}))
    policy.write_text(json.dumps({"checks": ["p"]}))
    assert run("list", PROJECT, "--limit", 5).exit_code == 0
    assert run("verifications", PROJECT, RUN, "--cursor", "c").exit_code == 0
    assert run("next-actions", PROJECT, RUN).exit_code == 0
    prepare = ("verification", PROJECT, RUN, "prepare", "--payload", body, "--policy", policy)
    assert run(*prepare).exit_code == 0
    advance = ("verification", PROJECT, RUN, "advance", "--session", OTHER, "--payload", body)
    assert run(*advance).exit_code == 0
    recovery = ("application", PROJECT, RUN, "recovery-preview", "--execution", OTHER)
    assert run(*recovery).exit_code == 2
    assert run(*recovery, "--payload", body).exit_code == 0
    assert run("complete-task", PROJECT, RUN, 3, "task", "--no-change", policy).exit_code == 0
    assert [item[0] for item in sent] == [
        "?limit=5",
        f"/{RUN}/verifications?limit=20&cursor=c",
        f"/{RUN}/next-actions",
        f"/{RUN}/verification/prepare",
        f"/{RUN}/verification/{OTHER}/advance",
        f"/{RUN}/application/{OTHER}/recovery/preview",
        f"/{RUN}/complete-task",
    ]
    assert sent[3][1] == {"checks": [], "policy": {"checks": ["p"]}}
    assert sent[4][2] > 360 and sent[6][1]["no_change"] == {"checks": ["p"]}


def test_a_refusal_keeps_the_stable_code_and_detail_only() -> None:
    def error(raw: bytes) -> HTTPError:
        return HTTPError("http://localhost", 422, "x", Message(), io.BytesIO(raw))

    detail = {"code": "BUILD_INPUT_REJECTED", "reason": "ANCHOR_AMBIGUOUS", "detail": {"lines": 2}}
    assert build.refusal(error(json.dumps({"detail": detail}).encode())) == {
        "reason": "BUILD_INPUT_REJECTED",
        "cause": "ANCHOR_AMBIGUOUS",
        "detail": {"lines": 2},
    }
    assert build.refusal(error(b"<html>")) == {} and build.refusal(ValueError()) == {}
