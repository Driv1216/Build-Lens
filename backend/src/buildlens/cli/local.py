"""The local runtime shared by the command groups that call application services directly."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager

import typer

from buildlens.core.config import get_settings
from buildlens.infrastructure.runtime import LocalRuntime


@contextmanager
def local_runtime() -> Iterator[LocalRuntime]:
    """Yield a runtime and close it. A refusal BuildLens defines ends the command with its message;
    any other error is a fault and keeps its traceback."""
    runtime = LocalRuntime(get_settings())
    try:
        yield runtime
    except Exception as error:
        if not type(error).__module__.startswith("buildlens.application."):
            raise
        typer.echo(f"error: {error or type(error).__name__}", err=True)
        raise typer.Exit(1) from None
    finally:
        asyncio.run(runtime.close())
