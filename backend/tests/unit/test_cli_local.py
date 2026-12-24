"""Refusals end a local command with one line; faults are not hidden."""

from __future__ import annotations

import pytest
import typer

from buildlens.application.flow import FlowNotFoundError
from buildlens.cli import local


class _Runtime:
    closed = 0

    def __init__(self, settings: object) -> None:
        pass

    async def close(self) -> None:
        _Runtime.closed += 1


@pytest.fixture(autouse=True)
def _runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    _Runtime.closed = 0
    monkeypatch.setattr(local, "LocalRuntime", _Runtime)
    monkeypatch.setattr(local, "get_settings", lambda: None)


def test_a_refusal_is_one_line_and_exit_code_one(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(typer.Exit) as caught, local.local_runtime():
        raise FlowNotFoundError("Symbol not found in the flow model.")
    assert caught.value.exit_code == 1 and _Runtime.closed == 1
    assert capsys.readouterr().err == "error: Symbol not found in the flow model.\n"


def test_a_fault_keeps_its_type() -> None:
    with pytest.raises(KeyError), local.local_runtime():
        raise KeyError("bug")
    assert _Runtime.closed == 1
