"""Schema state, verified backups and upgrades against a real PostgreSQL server."""

from __future__ import annotations

import json
import shutil
import stat
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import Engine, create_engine, text
from typer.testing import CliRunner

from buildlens.cli.main import app
from buildlens.core.config import Settings, get_settings
from buildlens.infrastructure import database_admin
from buildlens.infrastructure.database_admin import (
    DatabaseAdminError,
    create_backup,
    schema_state,
    warn_on_schema_mismatch,
)
from tests.jobs_support import project

pytestmark = pytest.mark.integration
OLD = pytest.mark.parametrize("pg_engine", ["0044_reviews"], indirect=True)
needs_tools = pytest.mark.skipif(
    not shutil.which("pg_dump") or not shutil.which("pg_restore"), reason="PostgreSQL client tools"
)
runner = CliRunner()


def test_schema_state_names_each_mismatch(
    pg_engine: Engine, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    assert schema_state(settings).state == "current"
    with pg_engine.begin() as connection:
        connection.execute(text("UPDATE alembic_version SET version_num='0044_reviews'"))
    behind = schema_state(settings)
    assert behind.state == "behind" and behind.pending[0] == "0045_background_jobs"
    monkeypatch.setattr(database_admin.log, "disabled", False)
    warn_on_schema_mismatch(settings)
    assert "buildlens db upgrade" in caplog.text
    with pg_engine.begin() as connection:
        connection.execute(text("UPDATE alembic_version SET version_num='9999_future'"))
    assert schema_state(settings).state == "unknown_revision"
    assert runner.invoke(app, ["db", "upgrade", "--yes"]).exit_code == 1
    with pg_engine.begin() as connection:
        connection.execute(text("DROP TABLE alembic_version"))
    assert schema_state(settings).state == "uninitialized"
    unreachable = Settings(database_url="postgresql+psycopg://nobody:x@127.0.0.1:1/none")
    assert schema_state(unreachable).state == "unreachable"


@needs_tools
@OLD
def test_upgrade_backs_up_first_and_the_backup_restores_the_old_database(
    pg_engine: Engine, tmp_path: Path
) -> None:
    owner = project(pg_engine)
    arguments = ["db", "upgrade", "--yes", "--output-dir", str(tmp_path / "backups")]
    result = runner.invoke(app, arguments)
    assert result.exit_code == 0, result.output
    assert schema_state(get_settings()).state == "current"
    (dump,) = (tmp_path / "backups").glob("*.dump")
    assert stat.S_IMODE(dump.stat().st_mode) == 0o600
    manifest = json.loads(dump.with_suffix(".json").read_text())
    assert manifest["revision"] == ["0044_reviews"] and manifest["path"] == dump.name

    name = f"buildlens_test_{uuid4().hex}"
    admin = create_engine(pg_engine.url, isolation_level="AUTOCOMMIT")
    target = pg_engine.url.set(database=name)
    try:
        with admin.connect() as connection:
            connection.execute(text(f'CREATE DATABASE "{name}" TEMPLATE template0'))
        done = subprocess.run(
            ["pg_restore", "--no-owner", "--dbname",
             target.set(drivername="postgresql").render_as_string(hide_password=False), str(dump)],
            capture_output=True,
            text=True,
            check=False,
        )  # fmt: skip
        # Client tools newer than the server set a parameter it does not know; nothing else fails.
        errors = [line for line in done.stderr.splitlines() if "error:" in line]
        assert all("transaction_timeout" in line for line in errors), done.stderr
        restored = create_engine(target)
        with restored.connect() as connection:
            assert connection.scalar(text("SELECT id FROM projects")) == owner
            assert connection.scalar(text("SELECT to_regclass('background_jobs')")) is None
        restored.dispose()
    finally:
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()
    assert runner.invoke(app, arguments).output.strip() == "schema: current"


@needs_tools
def test_a_backup_that_misses_a_table_is_refused_and_removed(
    pg_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[list[str]] = []
    run = database_admin._run

    def record(arguments: list[str], environment: dict[str, str]) -> str:
        seen.append(arguments)
        return run(arguments, environment)

    monkeypatch.setattr(database_admin, "_run", record)
    monkeypatch.setattr(database_admin, "_tables", lambda _: {("public", "not_dumped")})
    settings = get_settings()
    with pytest.raises(DatabaseAdminError) as refused:
        create_backup(settings, tmp_path)
    assert refused.value.code == "BACKUP_INCOMPLETE" and list(tmp_path.iterdir()) == []
    password = pg_engine.url.password
    assert password is None or not any(f":{password}@" in item for call in seen for item in call)


@OLD
def test_upgrade_refuses_without_tools_and_while_a_worker_is_live(
    pg_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = runner.invoke(app, ["db", "upgrade", "--yes", "--pg-bin", str(tmp_path)])
    assert missing.exit_code == 1 and "PG_TOOLS_MISSING" in missing.output
    assert schema_state(get_settings()).state == "behind"
    monkeypatch.setattr("buildlens.cli.db.live_workers", lambda _: 1)
    active = runner.invoke(app, ["db", "upgrade", "--yes", "--without-backup"])
    assert active.exit_code == 1 and "WORKERS_ACTIVE" in active.output
    assert schema_state(get_settings()).state == "behind"


def test_doctor_fails_on_a_schema_mismatch(pg_engine: Engine) -> None:
    with pg_engine.begin() as connection:
        connection.execute(text("UPDATE alembic_version SET version_num='0044_reviews'"))
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 1 and "schema: behind" in result.output
