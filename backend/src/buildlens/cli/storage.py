"""JSON storage inventory and owner-approved, digest-bound maintenance."""

import json
from collections.abc import Callable
from pathlib import Path

import typer
from sqlalchemy.exc import SQLAlchemyError

from buildlens.core.config import get_settings
from buildlens.infrastructure.database_admin import DatabaseAdminError
from buildlens.infrastructure.persistence.database import create_database_engine
from buildlens.infrastructure.persistence.retention import Retention, RetentionError

app = typer.Typer(help="Measure storage, review a retention plan and apply one confirmed batch.")


def _run(operation: Callable[[Retention], object]) -> None:
    settings = get_settings()
    engine = create_database_engine(settings)
    try:
        typer.echo(json.dumps(operation(Retention(engine, settings)), indent=2, sort_keys=True))
    except RetentionError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from None
    except DatabaseAdminError as exc:
        typer.echo(exc.code, err=True)
        raise typer.Exit(1) from None
    except (SQLAlchemyError, OSError, ValueError, KeyError, TypeError):
        typer.echo("STORAGE_CHECK_FAILED", err=True)
        raise typer.Exit(1) from None
    finally:
        engine.dispose()


@app.command()
def report() -> None:
    """Read-only inventory with the default 30-day policy."""
    _run(Retention.report)


@app.command()
def plan(older_than_days: int = typer.Option(..., min=0, max=36500)) -> None:
    """Retain one preview. Review its remove list and digest before applying."""
    _run(lambda store: store.plan(older_than_days))


@app.command()
def apply(
    digest: str,
    confirm: bool = typer.Option(
        False, "--confirm", help="Permanently delete this reviewed batch."
    ),
    output_dir: Path | None = typer.Option(None, "--output-dir", help="Verified backup directory."),
    pg_bin: Path | None = typer.Option(
        None, "--pg-bin", help="Directory with pg_dump and pg_restore."
    ),
) -> None:
    """Recheck the reviewed digest, make a verified backup and commit one batch."""
    _run(lambda store: store.apply(digest, confirm=confirm, output_dir=output_dir, pg_bin=pg_bin))
