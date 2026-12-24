"""Database status, verified backup and upgrade."""

from __future__ import annotations

from pathlib import Path

import typer

from buildlens.core.config import get_settings
from buildlens.infrastructure.database_admin import (
    Backup,
    DatabaseAdminError,
    create_backup,
    live_workers,
    schema_state,
    upgrade,
)

app = typer.Typer(help="Inspect, back up and upgrade the BuildLens database.")

PgBin = typer.Option(None, "--pg-bin", help="Directory with pg_dump and pg_restore.")
Output = typer.Option(None, "--output-dir", help="Default: ~/.buildlens/backups")


def _fail(error: DatabaseAdminError) -> None:
    typer.echo(f"{error.code}: {error}", err=True)
    raise typer.Exit(code=1) from None


def _describe(backup: Backup) -> None:
    typer.echo(f"backup: {backup.path}")
    typer.echo(f"  {backup.size_bytes} bytes, {backup.tables} tables, sha256 {backup.sha256}")
    typer.echo("  verified: every table is listed and the archive reads to the end")
    for path in backup.not_included:
        typer.echo(f"  not included, copy it yourself: {path}")


@app.command()
def status() -> None:
    """Compare the database schema with this version. Exits 1 unless they match."""
    try:
        state = schema_state(get_settings())
    except DatabaseAdminError as error:
        _fail(error)
    typer.echo(f"schema: {state.message}")
    for revision in state.pending:
        typer.echo(f"  pending: {revision}")
    if state.state != "current":
        raise typer.Exit(code=1)


@app.command()
def backup(output_dir: Path | None = Output, pg_bin: Path | None = PgBin) -> None:
    """Write a custom-format dump and verify it before reporting success."""
    try:
        _describe(create_backup(get_settings(), output_dir, pg_bin))
    except DatabaseAdminError as error:
        _fail(error)


@app.command("upgrade")
def upgrade_command(
    yes: bool = typer.Option(False, "--yes", help="Do not ask for confirmation."),
    without_backup: bool = typer.Option(
        False, "--without-backup", help="Migrate although no backup could be made or verified."
    ),
    output_dir: Path | None = Output,
    pg_bin: Path | None = PgBin,
) -> None:
    """Back up, verify the backup, then apply the pending migrations."""
    settings = get_settings()
    try:
        state = schema_state(settings)
        typer.echo(f"schema: {state.message}")
        if state.state == "current":
            return
        if state.state in {"unreachable", "unknown_revision"}:
            raise typer.Exit(code=1)
        if live_workers(settings):
            raise DatabaseAdminError("WORKERS_ACTIVE", "Stop every `buildlens worker` first.")
        if state.pending:
            typer.echo("pending: " + ", ".join(state.pending))
        typer.echo("Stop the BuildLens API before continuing.")
        if not yes:
            typer.confirm("Upgrade now?", abort=True)
        if state.state == "behind":
            if without_backup:
                typer.echo("backup: skipped at your request; a failed upgrade cannot be undone")
            else:
                _describe(create_backup(settings, output_dir, pg_bin))
        result = upgrade(settings)
    except DatabaseAdminError as error:
        _fail(error)
    typer.echo(f"schema: {result.message}")
    if result.state != "current":
        raise typer.Exit(code=1)
