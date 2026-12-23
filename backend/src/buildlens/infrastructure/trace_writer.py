"""Single bounded diagnostic writer with no inherited execution budget or agent state."""

from contextvars import Context
from queue import Empty, Full, Queue
from threading import Event, Thread
from typing import Any
from uuid import UUID

from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from buildlens.infrastructure.persistence.observability_schema import TRACES
from buildlens.infrastructure.persistence.observatory import Records


class TraceWriter:
    def __init__(self, url: str, limit: int = 10000):
        self.limit = limit
        self.capacity_drops = 0
        self.engine = create_engine(
            url,
            pool_size=1,
            max_overflow=0,
            pool_timeout=0.25,
            hide_parameters=True,
            connect_args={"connect_timeout": 2},
        )
        self.queue: Queue[tuple[UUID, dict[str, Any]]] = Queue(maxsize=64)
        self.stopping = Event()
        self.dropped = self.failed = self.saved = 0
        self.worker = Thread(target=Context().run, args=(self._consume,), daemon=True)
        self.worker.start()

    def submit(self, project: UUID, data: dict[str, Any]) -> None:
        try:
            self.queue.put_nowait((project, data))
        except Full:
            self.dropped += 1

    def _consume(self) -> None:
        try:
            while not self.stopping.is_set() or not self.queue.empty():
                try:
                    project, data = self.queue.get(timeout=0.2)
                except Empty:
                    continue
                try:
                    with Session(self.engine) as session, session.begin():
                        session.execute(text("SET LOCAL statement_timeout = '1500ms'"))
                        session.execute(text("SET LOCAL lock_timeout = '250ms'"))
                        # This budget applies only to passive diagnostics. It must never
                        # discard an incident, trial record or authoritative execution.
                        session.execute(
                            text("SELECT pg_advisory_xact_lock(:key)"),
                            {"key": int.from_bytes(project.bytes[:8], "big", signed=True)},
                        )
                        full = session.scalar(
                            select(TRACES.c.id)
                            .where(
                                TRACES.c.project_id == project,
                                TRACES.c.source == "observed",
                            )
                            .offset(self.limit - 1)
                            .limit(1)
                        )
                        if full:
                            self.capacity_drops += 1
                            continue
                        Records(session, project).trace(data)
                    self.saved += 1
                except Exception:
                    self.failed += 1
                finally:
                    self.queue.task_done()
        finally:
            self.engine.dispose()

    def close(self) -> None:
        self.stopping.set()
        self.worker.join(timeout=3)
