"""Schema state, verified backups and upgrades of the BuildLens database.

A backup covers the database only. Files BuildLens keeps outside it (skill quarantine, Build and lab
roots, evaluation archives) are named so the operator can copy them; they are never included.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
from contextlib import suppress
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

import buildlens
from alembic import command
from buildlens.core.config import Settings

log = logging.getLogger("buildlens.database")
BACKUP_CONTRACT = "database-backup.v1"
DEFAULT_BACKUP_ROOT = "~/.buildlens/backups"
_TABLE_DATA = re.compile(r"^\d+; \d+ \d+ TABLE DATA (\S+) (.+) \S+$")


class DatabaseAdminError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class SchemaState:
    """``unknown_revision`` means the database was migrated by code this install does not have."""

    state: Literal["current", "behind", "uninitialized", "unknown_revision", "unreachable"]
    current: tuple[str, ...]
    expected: tuple[str, ...]
    pending: tuple[str, ...] = ()

    @property
    def message(self) -> str:
        if self.state == "behind":
            return (
                f"behind by {len(self.pending)} migration(s); run `buildlens db upgrade` "
                f"(at {', '.join(self.current)}, needs {', '.join(self.expected)})"
            )
        if self.state == "uninitialized":
            return "not initialized; run `buildlens db upgrade`"
        if self.state == "unknown_revision":
            return (
                f"at {', '.join(self.current)}, which this version does not know; "
                "use a newer BuildLens or restore a matching backup"
            )
        return self.state


def migrations_root() -> Path:
    """The packaged migrations, or the source checkout's."""
    package = Path(buildlens.__file__).resolve().parent
    for candidate in (package / "_alembic", package.parents[1] / "alembic"):
        if (candidate / "env.py").is_file():
            return candidate
    raise DatabaseAdminError(
        "MIGRATIONS_NOT_INSTALLED", "This installation does not include the database migrations."
    )


def _config() -> Config:
    config = Config()
    config.set_main_option("script_location", str(migrations_root()).replace("%", "%%"))
    return config


def _admin_engine(settings: Settings) -> Engine:
    return create_engine(
        settings.database_url,
        poolclass=NullPool,
        hide_parameters=True,
        connect_args={"connect_timeout": 3},
    )


def schema_state(settings: Settings) -> SchemaState:
    scripts = ScriptDirectory.from_config(_config())
    expected = tuple(sorted(scripts.get_heads()))
    engine = _admin_engine(settings)
    try:
        with engine.connect() as connection:
            if connection.scalar(text("SELECT to_regclass('alembic_version')")) is None:
                return SchemaState("uninitialized", (), expected)
            current = tuple(
                sorted(connection.scalars(text("SELECT version_num FROM alembic_version")))
            )
    except SQLAlchemyError:
        return SchemaState("unreachable", (), expected)
    finally:
        engine.dispose()
    if not current:
        return SchemaState("uninitialized", (), expected)
    known = {script.revision for script in scripts.walk_revisions()}
    if not set(current) <= known:
        return SchemaState("unknown_revision", current, expected)
    if current == expected:
        return SchemaState("current", current, expected)
    applied = {item.revision for item in scripts.iterate_revisions(current, "base")}
    pending = tuple(
        item.revision
        for item in reversed(list(scripts.walk_revisions()))
        if item.revision not in applied
    )
    return SchemaState("behind", current, expected, pending)


def _tool(name: str, pg_bin: Path | None) -> str:
    found = str(pg_bin / name) if pg_bin else shutil.which(name)
    if not found or not Path(found).is_file():
        raise DatabaseAdminError(
            "PG_TOOLS_MISSING",
            f"{name} was not found. Install the PostgreSQL client tools or pass --pg-bin.",
        )
    return found


def _run(arguments: list[str], environment: dict[str, str]) -> str:
    done = subprocess.run(arguments, env=environment, capture_output=True, text=True, check=False)
    if done.returncode:
        detail = (done.stderr.strip().splitlines() or ["no diagnostic"])[-1]
        raise DatabaseAdminError("BACKUP_FAILED", f"{Path(arguments[0]).name}: {detail[:500]}")
    return done.stdout


def _tables(settings: Settings) -> set[tuple[str, str]]:
    engine = _admin_engine(settings)
    try:
        with engine.connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT n.nspname,c.relname FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid=c.relnamespace WHERE c.relkind='r' "
                    "AND n.nspname NOT IN ('pg_catalog','information_schema') "
                    "AND n.nspname NOT LIKE 'pg\\_%' AND NOT EXISTS (SELECT 1 FROM pg_depend d "
                    "WHERE d.objid=c.oid AND d.deptype='e')"
                )
            )
            return {(row[0], row[1]) for row in rows}
    except SQLAlchemyError as error:
        raise DatabaseAdminError("DATABASE_UNREACHABLE", "The database is unreachable.") from error
    finally:
        engine.dispose()


@dataclass(frozen=True, slots=True)
class Backup:
    path: Path
    size_bytes: int
    sha256: str
    tables: int
    revision: tuple[str, ...]
    not_included: tuple[str, ...]


def files_outside_the_database(settings: Settings) -> tuple[str, ...]:
    roots = (
        settings.skill_artifact_root,
        settings.build_workspace_root,
        settings.build_runtime_root,
        settings.lab_root,
        settings.evaluation_archive_root,
    )
    return tuple(str(path) for root in roots if root and (path := Path(root).expanduser()).exists())


def create_backup(
    settings: Settings, directory: Path | None = None, pg_bin: Path | None = None
) -> Backup:
    """Dump, then prove the archive is usable before it gets its final name.

    ``pg_restore --list`` must name the data of every table, and a full ``pg_restore`` to nowhere
    must read and decompress the whole archive. That proves the file, not a restored database.
    """
    dump, restore = _tool("pg_dump", pg_bin), _tool("pg_restore", pg_bin)
    state = schema_state(settings)
    expected = _tables(settings)
    url = make_url(settings.database_url).set(drivername="postgresql")
    environment = {
        key: value for key, value in os.environ.items() if key in {"PATH", "HOME", "LANG", "TMPDIR"}
    }
    if url.password:
        environment["PGPASSWORD"] = str(url.password)
    environment["PGCONNECT_TIMEOUT"] = "10"
    target = (directory or Path(DEFAULT_BACKUP_ROOT)).expanduser()
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    final = target / f"{url.database}-{stamp}.dump"
    partial = final.with_suffix(".partial")
    os.close(os.open(partial, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    try:
        # The password travels in the environment; an argument would be visible to other users.
        source = url.set(password=None).render_as_string(hide_password=False)
        _run([dump, "--format=custom", f"--file={partial}", "--no-password", source], environment)
        listing = _run([restore, "--list", str(partial)], environment)
        listed = {
            (match[1], match[2])
            for line in listing.splitlines()
            if (match := _TABLE_DATA.match(line))
        }
        missing = expected - listed
        if missing:
            raise DatabaseAdminError(
                "BACKUP_INCOMPLETE", f"The backup does not contain {len(missing)} table(s)."
            )
        _run([restore, f"--file={os.devnull}", str(partial)], environment)
        with partial.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        partial.replace(final)
    except BaseException:
        with suppress(OSError):
            partial.unlink()
        raise
    backup = Backup(
        final,
        final.stat().st_size,
        digest,
        len(listed),
        state.current,
        files_outside_the_database(settings),
    )
    manifest = {
        **asdict(backup),
        "contract": BACKUP_CONTRACT,
        "path": final.name,
        "created_at": stamp,
        "buildlens": buildlens.__version__,
    }
    final.with_suffix(".json").write_text(json.dumps(manifest, indent=2) + "\n")
    return backup


def live_workers(settings: Settings) -> int:
    engine = _admin_engine(settings)
    try:
        with engine.connect() as connection:
            if connection.scalar(text("SELECT to_regclass('background_workers')")) is None:
                return 0
            return int(
                connection.scalar(
                    text(
                        "SELECT count(*) FROM background_workers WHERE stopped_at IS NULL "
                        "AND seen_at > clock_timestamp() - interval '30 seconds'"
                    )
                )
                or 0
            )
    finally:
        engine.dispose()


def upgrade(settings: Settings) -> SchemaState:
    """Apply every pending migration in one transaction, then report the resulting state.

    ``alembic/env.py`` reads the process settings, so ``settings`` must be those."""
    command.upgrade(_config(), "head")
    return schema_state(settings)


def warn_on_schema_mismatch(settings: Settings) -> None:
    """Startup check, run off the event loop: the API still starts, but says why reads will fail."""
    try:
        state = schema_state(settings)
    except Exception as error:
        log.warning("database schema could not be checked (%s)", type(error).__name__)
        return
    if state.state not in {"current", "unreachable"}:
        log.warning("database schema is %s", state.message)
