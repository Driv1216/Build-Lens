"""Real PostgreSQL reservations, late returns, and physical recovery for runtime v3."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from buildlens.api.main import create_app
from buildlens.application.investigations import Investigator
from buildlens.application.tools import ToolError
from buildlens.core.config import Settings
from buildlens.domain.investigation import Checkpoint, Intent
from buildlens.infrastructure.persistence.investigations import Investigations
from buildlens.infrastructure.planning_runtime import planning_runtime
from tests.semantic_support import CatalogStack

pytestmark = pytest.mark.integration
NativeContext = tuple[Investigator, Checkpoint, sessionmaker[Session]]


@pytest.fixture
def native_context(pg_engine: Engine, tmp_path: Path) -> Iterator[NativeContext]:
    (tmp_path / "service.py").write_text("def calculate():\n    return 2\n")
    stack = CatalogStack(pg_engine, tmp_path)
    snapshot = stack.prepared()
    with TestClient(
        create_app(Settings(database_url=pg_engine.url.render_as_string(hide_password=False)))
    ) as client:
        native = planning_runtime(client.app.state).investigator
        state = native.create(
            stack.project.id,
            Intent(
                snapshot_id=snapshot.id,
                question="Which boundary changes the submitted title?",
                profile="standard",
            ),
            uuid4(),
        )
        yield native, state, client.app.state.session_factory


def test_reservation_is_exclusive_across_connections_and_late_cancelled_return_stays_cancelled(
    native_context: NativeContext,
) -> None:
    native, state, sessions = native_context
    barrier = Barrier(2)

    def reserve(operation: UUID) -> Checkpoint | ToolError:
        barrier.wait()
        try:
            return Investigations(sessions).reserve_runtime(
                state.project, state.id, state.checkpoint, operation, "a" * 64, 15, 3
            )
        except ToolError as error:
            return error

    operations = [uuid4(), uuid4()]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(reserve, operations))
    winners = [result for result in results if not isinstance(result, ToolError)]
    assert len(winners) == 1
    current = Investigations(sessions).get(state.project, state.id)
    assert current.runtime_execution is not None and current.runtime_execution in operations
    assert current.usage["native_attempts"] == state.usage.get("native_attempts", 0) + 3
    assert current.usage["active_ms"] == state.usage.get("active_ms", 0) + 15000
    with pytest.raises(ToolError, match="RUNTIME_RECOVERY_REQUIRED"):
        native.store.claim(state.project, state.id, current.checkpoint, uuid4())
    cancelled = native.control(state.project, state.id, current.checkpoint, uuid4(), "cancel")
    operation = current.runtime_execution
    result = native.store.settle_runtime(
        state.project,
        state.id,
        operation,
        {"workflow": str(uuid4()), "status": "complete"},
        15,
        3000,
        True,
    )
    assert result.status == cancelled.status == "cancelled"
    assert result.runtime_execution is None and result.runtime_results[str(operation)]
    assert result.evidence == cancelled.evidence
    replay = native.store.settle_runtime(
        state.project,
        state.id,
        operation,
        {"workflow": str(uuid4()), "status": "complete"},
        15,
        3000,
        True,
    )
    assert replay.checkpoint == result.checkpoint


def test_uncertain_stop_remains_reserved_until_exact_operation_stop_is_confirmed(
    native_context: NativeContext,
) -> None:
    native, state, sessions = native_context
    operation = uuid4()
    reserved = native.store.reserve_runtime(
        state.project, state.id, state.checkpoint, operation, "a" * 64, 15, 3
    )
    summary = {"workflow": str(uuid4()), "status": "uncertain"}
    pending = native.store.settle_runtime(
        state.project, state.id, operation, summary, 15, 15000, False
    )
    assert pending.runtime_execution == operation
    assert Investigations(sessions).get(state.project, state.id).usage == pending.usage
    settled = Investigations(sessions).settle_runtime(
        state.project, state.id, operation, summary, 15, 15000, True
    )
    assert settled.runtime_execution is None
    assert settled.checkpoint > pending.checkpoint > reserved.checkpoint
    with pytest.raises(ToolError, match="WORK_LIMIT_ACTIVE_MS"):
        native.store.reserve_runtime(
            state.project, state.id, settled.checkpoint, uuid4(), "b" * 64, 120, 1
        )


def test_observability_tracks_post_commit_stop_without_duplicate_refund(
    native_context: NativeContext,
) -> None:
    from buildlens.application.diagnosis import inspect_trace
    from buildlens.application.tracing import Episode, span
    from buildlens.infrastructure.persistence.observatory import Records

    native, state, sessions = native_context
    operation = uuid4()
    report = {"workflow": str(uuid4()), "status": "uncertain"}
    episode = Episode(state.project)
    with episode.activate(), span("runtime.job"):
        native.store.reserve_runtime(
            state.project, state.id, state.checkpoint, operation, "a" * 64, 15, 3
        )
        pending = native.store.settle_runtime(
            state.project, state.id, operation, report, 15, 3000, False
        )
        assert pending.runtime_execution == operation
        reopened = Investigations(sessions)
        settled = reopened.settle_runtime(
            state.project, state.id, operation, report, 15, 3000, True
        )
        replay = reopened.settle_runtime(state.project, state.id, operation, report, 15, 3000, True)
    assert replay.usage == settled.usage
    assert replay.checkpoint == settled.checkpoint
    data = episode.finish()
    changes = [
        e["attributes"]["released"] for e in data["events"] if e["kind"] == "reservation_transition"
    ]
    assert changes == [False, True]
    checks = inspect_trace(data)
    assert checks["attribution"] == "unresolved"
    assert [f["code"] for f in checks["findings"]] == ["reservation_held"]
    with sessions.begin() as session:
        assert Records(session, state.project).trace(data) == episode.id
