"""A ``threading.Lock`` lookalike that also excludes other BuildLens processes.

It holds a local lock and a session-level PostgreSQL advisory lock, so the API, a worker and a CLI
command never run the same expensive operation at once. It is an efficiency and memory bound, not
an authority: publication still depends on each store's own compare-and-set. If the database drops
the session, the advisory part is released early and only that bound is lost.
"""

from __future__ import annotations

import contextlib
import time
from threading import Lock

from sqlalchemy import Connection, Engine, text

_POLL_SECONDS = 0.05


class CrossProcessLock:
    def __init__(self, engine: Engine, name: str) -> None:
        """``engine`` must be AUTOCOMMIT, so a held lock never pins an open transaction."""
        self._engine, self._key = engine, f"buildlens.lock:{name}"
        self._local = Lock()
        self._connection: Connection | None = None

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        deadline = time.monotonic() + timeout if blocking and timeout >= 0 else None
        if not self._local.acquire(blocking, timeout):
            return False
        connection: Connection | None = None
        try:
            connection = self._engine.connect()
            while not connection.execute(
                text("SELECT pg_try_advisory_lock(hashtextextended(:key, 0))"), {"key": self._key}
            ).scalar_one():
                if not blocking or (deadline is not None and time.monotonic() >= deadline):
                    connection.close()
                    self._local.release()
                    return False
                time.sleep(_POLL_SECONDS)
        except BaseException:
            if connection is not None:
                self._discard(connection)
            self._local.release()
            raise
        self._connection = connection
        return True

    def release(self) -> None:
        connection, self._connection = self._connection, None
        if connection is None:
            raise RuntimeError("release unlocked lock")
        try:
            released = connection.execute(
                text("SELECT pg_advisory_unlock(hashtextextended(:key, 0))"), {"key": self._key}
            ).scalar_one()
            if released:
                connection.close()
            else:
                self._discard(connection)
        except Exception:
            # Ending the session is the other way to release it; never return it to the pool.
            self._discard(connection)
        finally:
            self._local.release()

    @staticmethod
    def _discard(connection: Connection) -> None:
        with contextlib.suppress(Exception):
            connection.invalidate()
        with contextlib.suppress(Exception):
            connection.close()

    def locked(self) -> bool:
        """Whether this process holds it; another process may hold it when this is False."""
        return self._local.locked()

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, *_: object) -> None:
        self.release()
