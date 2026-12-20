import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from typer.testing import CliRunner

from buildlens.cli.main import app


def test_runtime_cli_uses_project_scoped_api_and_exact_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, run = uuid4(), uuid4()
    payload = {'generation': 2, 'request': str(uuid4())}
    path = tmp_path / 'mutation.json'
    path.write_text(json.dumps(payload))
    calls: list[tuple[str, dict[str, Any] | None]] = []

    def fake_call(
        api: str, endpoint: str, body: dict[str, Any] | None = None
    ) -> dict[str, str]:
        calls.append((endpoint, body))
        return {'status': 'paused'}

    monkeypatch.setattr('buildlens.cli.runtime.call_endpoint', fake_call)
    result = CliRunner().invoke(app, ['runtime', 'control', str(project), str(run),
                                     'advance', str(path)])
    assert result.exit_code == 0, result.output
    assert calls == [(f'/projects/{project}/runtime/workflows/{run}/advance', payload)]
