"""Running migrations inside a process must not switch off BuildLens's own warnings."""

import logging
from pathlib import Path

from alembic.config import Config
from sqlalchemy import Engine

from alembic import command


def test_buildlens_loggers_survive_a_migration(pg_engine: Engine) -> None:
    logger = logging.getLogger("buildlens.config")
    config = Config(str(Path(__file__).parents[2] / "alembic.ini"))
    config.set_main_option("script_location", str(Path(__file__).parents[2] / "alembic"))
    command.current(config)
    assert not logger.disabled
