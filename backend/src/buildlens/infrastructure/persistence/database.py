"""The main database engine: bounded waits everywhere, shorter ones where a store needs them."""

from collections.abc import Generator
from typing import Any

from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from buildlens.core.config import Settings


def _connect_args(settings: Settings) -> dict[str, Any]:
    """Server-side ceilings for every session, kept as startup options so they cost no round trip.

    Options and timeouts written in the database URL win: libpq applies the last value it is given.
    ``SET LOCAL`` in a store overrides both for its own transaction.
    """
    query = make_url(settings.database_url).query
    limits = {
        "lock_timeout": settings.database_lock_timeout_seconds,
        "statement_timeout": settings.database_statement_timeout_seconds,
        "idle_in_transaction_session_timeout": settings.database_idle_transaction_timeout_seconds,
    }
    # PostgreSQL reads 0 as "no limit", so a sub-millisecond value rounds up.
    options = [f"-c {name}={max(1, round(value * 1000))}" for name, value in limits.items()]
    configured = query.get("options", ())
    options.extend([configured] if isinstance(configured, str) else configured)
    arguments: dict[str, Any] = {"options": " ".join(options)}
    if "connect_timeout" not in query:
        arguments["connect_timeout"] = settings.database_connect_timeout_seconds
    return arguments


def create_database_engine(settings: Settings) -> Engine:
    return create_engine(
        settings.database_url,
        pool_pre_ping=True,
        hide_parameters=True,
        pool_size=settings.database_pool_size,
        max_overflow=settings.database_pool_overflow,
        pool_timeout=settings.database_pool_timeout_seconds,
        connect_args=_connect_args(settings),
    )


def create_session_factory(settings: Settings) -> sessionmaker[Session]:
    return create_session_factory_from_engine(create_database_engine(settings))


def create_session_factory_from_engine(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_session(session_factory: sessionmaker[Session]) -> Generator[Session, None, None]:
    session = session_factory()
    try:
        yield session
    finally:
        session.close()
