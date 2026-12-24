"""The main engine bounds every wait, and a URL or a store can still choose its own limits."""

from __future__ import annotations

import time
from typing import Any

import psycopg
import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.pool import QueuePool

from buildlens.core.config import Settings
from buildlens.infrastructure.persistence.database import _connect_args, create_database_engine

pytestmark = pytest.mark.integration
NAMES = ("lock_timeout", "statement_timeout", "idle_in_transaction_session_timeout")


def _engine(engine: Engine, query: str = "", **values: Any) -> Engine:
    url = engine.url.render_as_string(hide_password=False) + query
    return create_database_engine(Settings(database_url=url, **values))


def _limits(engine: Engine) -> list[str]:
    with engine.connect() as connection:
        return [str(connection.scalar(text(f"SHOW {name}"))) for name in NAMES]


def test_sessions_carry_the_configured_limits(pg_engine: Engine) -> None:
    default = _engine(pg_engine)
    override = _engine(pg_engine, "?options=-c%20lock_timeout%3D7s&connect_timeout=2")
    try:
        assert _limits(default) == ["1min", "15min", "15min"]
        assert isinstance(default.pool, QueuePool) and default.pool.size() == 10
        with default.begin() as connection:
            connection.execute(text("SET LOCAL statement_timeout = '2500ms'"))
            assert connection.scalar(text("SHOW statement_timeout")) == "2500ms"
        assert _limits(override) == ["7s", "15min", "15min"]  # The URL wins.
    finally:
        default.dispose()
        override.dispose()


def test_a_tiny_limit_does_not_become_no_limit(pg_engine: Engine) -> None:
    """Read without a transaction: SQLAlchemy opens one on connect, which 1 ms could end."""
    url = pg_engine.url.render_as_string(hide_password=False)
    tiny = Settings(database_url=url, database_idle_transaction_timeout_seconds=0.0001)
    address = pg_engine.url.set(drivername="postgresql").render_as_string(hide_password=False)
    with psycopg.connect(address, autocommit=True, **_connect_args(tiny)) as connection:
        row = connection.execute("SHOW idle_in_transaction_session_timeout").fetchone()
    assert row == ("1ms",)


def test_a_stuck_lock_and_an_exhausted_pool_end_quickly(pg_engine: Engine) -> None:
    engine = _engine(
        pg_engine,
        database_lock_timeout_seconds=0.2,
        database_pool_size=1,
        database_pool_overflow=0,
        database_pool_timeout_seconds=0.2,
    )
    try:
        with pg_engine.begin() as holder:
            holder.execute(text("LOCK TABLE projects IN ACCESS EXCLUSIVE MODE"))
            started = time.monotonic()
            with engine.connect() as waiting, pytest.raises(OperationalError) as failure:
                waiting.execute(text("SELECT count(*) FROM projects"))
            assert getattr(failure.value.orig, "sqlstate", None) == "55P03"
        with engine.connect(), pytest.raises(PoolTimeoutError):
            engine.connect()
        assert time.monotonic() - started < 10
    finally:
        engine.dispose()
