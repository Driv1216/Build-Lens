"""The CLI, API and stored observations on disposable PostgreSQL and scripted test data."""

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from buildlens.api.main import create_app
from buildlens.cli import agent_experiments, evaluation
from buildlens.domain.agent_experiments import NOTICE
from tests.integration.test_observability_platform import Context
from tests.integration.test_observability_platform import context as context
from tests.unit.test_agent_experiments import KEY, PIN, dataset, scripted


@pytest.mark.integration
def test_agent_commands(context: Context, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project, state = context
    state.settings.evaluation_archive_root = str(tmp_path)
    data = dataset(scripted(tmp_path, monkeypatch))
    path = tmp_path / "revision.json"
    path.write_text(data.model_dump_json())
    with TestClient(
        create_app(state.settings), headers={"Authorization": "Bearer " + "t" * 40}
    ) as client:

        def api(url: str, route: str, body: object | None = None) -> Any:
            endpoint = "/api/v1" + route
            r = client.get(endpoint) if body is None else client.post(endpoint, json=body)
            assert r.status_code == 200, r.text
            assert r.headers["cache-control"] == "no-store"
            return r.json()

        monkeypatch.setattr(agent_experiments, "call_endpoint", api)

        def command(*args: str) -> dict[str, Any]:
            r = CliRunner().invoke(evaluation.app, ["agents", *args], catch_exceptions=False)
            assert r.exit_code == 0, r.output
            assert NOTICE in r.output
            result: dict[str, Any] = json.loads(r.output)
            return result

        assert command("validate", str(path), str(tmp_path))["resolution"]["clusters"] == 1
        args = ("register", str(project), str(path), str(KEY), PIN)
        runs = command(*args)["comparisons"]
        assert runs == command(*args)["comparisons"]
        assert runs["single"]["id"] != runs["selfcheck"]["id"]
        root = f"/projects/{project}/observability"
        for run in runs.values():
            key = run["id"]
            assert command("report", str(project), key)["completed"] == 0
            for _ in range(2):
                assert command("run", str(project), key)["state"] == "scored"
            result = command("report", str(project), key)
            assert result == dict(
                decision="mechanics_only",
                qualification=NOTICE,
                expected=2,
                completed=2,
                budget_conserved=2,
                handoffs_valid=2,
                budget_exhausted=0,
                replay_hits=0,
                replay_misses=0,
            )
            assert api("", root + "/reports/" + key + "?judge=" + PIN) == result
            record = api("", root + "/records/experiments/" + key)["payload"]
            assert record["contract"]["registration"]["model_source"] == "scripted"
            assert record["state"] == "complete"
            assert not {"delta", "ci95", "arms", "adoption"} & record.keys()
