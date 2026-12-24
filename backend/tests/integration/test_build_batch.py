"""Shard batches, paging, terminal application and migration 0046 on PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from sqlalchemy import Engine, text

from alembic import command
from buildlens.application.tools import ToolError
from buildlens.infrastructure.persistence.build_verification import RECEIPTS
from tests.build_support import build_stack, work

pytestmark = pytest.mark.integration


def test_batch_commits_with_its_jobs_and_shards_settle_concurrently(
    pg_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = build_stack(pg_engine, tmp_path)
    build = stack.ready()
    run = build.grant.run
    state = stack.approved(build, count=3)
    monkeypatch.setattr(stack.runner, "deadline", lambda check: 20, raising=False)
    with pg_engine.begin() as connection:
        connection.execute(text("CREATE TABLE scripted_jobs (batch UUID, checks INT)"))
    insert = "INSERT INTO scripted_jobs VALUES (:batch, :checks)"

    def publish(session, pending):  # type: ignore[no-untyped-def]
        values = {"batch": pending.pending_batch.id, "checks": len(pending.pending_batch.shards)}
        session.execute(text(insert), values)

    def broken(session, pending):  # type: ignore[no-untyped-def]
        publish(session, pending)
        raise RuntimeError("job admission failed")

    arguments = (stack.project, run, state.id, state.generation)
    with pytest.raises(RuntimeError, match="job admission failed"):
        stack.engine.begin_batch(*arguments, uuid4(), publish=broken)
    # The jobs, the session and the charge roll back together.
    assert stack.journal.get(stack.project, run, state.id) == state
    assert stack.store.get(stack.project, run) == build
    request = uuid4()
    pending = stack.engine.begin_batch(*arguments, request, publish=publish)
    assert stack.engine.begin_batch(*arguments, request, publish=publish) == pending
    with pg_engine.connect() as connection:
        rows = connection.execute(text("SELECT * FROM scripted_jobs")).all()
    assert [tuple(row) for row in rows] == [(request, 3)]
    assert stack.store.get(stack.project, run).used["active_seconds"] == 60
    batch = pending.pending_batch
    assert batch is not None

    def shard(item):  # type: ignore[no-untyped-def]
        return stack.engine.record_shard(
            stack.project,
            run,
            state.id,
            batch.id,
            item.check,
            item.execution,
            pending.scope_digest,
            work(),
        )

    with ThreadPoolExecutor(3) as pool:
        receipts = list(pool.map(shard, batch.shards))
    assert [shard(item) for item in batch.shards] == receipts and stack.runner.calls == 3
    retained = stack.journal.receipts(stack.project, run, state.id)
    assert {item.receipt.id for item in retained} == {item.id for item in receipts}
    assert all(item.elapsed_ms is not None and item.elapsed_ms >= 0 for item in retained)
    settle = uuid4()
    combine = (stack.project, run, state.id, batch.id, pending.generation, settle)
    final = stack.engine.combine(*combine)
    assert stack.engine.combine(*combine) == final
    assert final.report is not None and final.report.status == "verified"
    assert stack.store.get(stack.project, run).used["active_seconds"] <= 3
    with pytest.raises(ToolError, match="VERIFICATION_BATCH_CHANGED"):
        stack.engine.combine(*combine[:-1], uuid4())


def test_a_changed_build_cannot_settle_a_batch_and_recovery_is_the_same_settlement(
    pg_engine: Engine, tmp_path: Path
) -> None:
    stack = build_stack(pg_engine, tmp_path)
    build = stack.ready()
    state = stack.approved(build, count=2)
    pending = stack.engine.begin_batch(
        stack.project, state.run, state.id, state.generation, uuid4()
    )
    batch = pending.pending_batch
    assert batch is not None
    recovered = stack.engine.recover(
        stack.project, state.run, state.id, pending.generation, uuid4(), pending.fingerprint
    )
    assert recovered.status == "complete" and recovered.report is not None
    assert recovered.report.status == "unverified"
    second = stack.approved(stack.store.get(stack.project, state.run), count=1)
    pending = stack.engine.begin_batch(
        stack.project, state.run, second.id, second.generation, uuid4()
    )
    current = stack.store.get(stack.project, state.run)
    stack.builds.cancel(stack.project, state.run, current.generation, uuid4())
    assert pending.pending_batch is not None
    with pytest.raises(ToolError, match="VERIFICATION_BUILD_CHANGED"):
        stack.engine.combine(
            stack.project,
            state.run,
            second.id,
            pending.pending_batch.id,
            pending.generation,
            uuid4(),
        )
    assert stack.journal.get(stack.project, state.run, second.id) == pending


def test_an_edited_receipt_row_is_refused(pg_engine: Engine, tmp_path: Path) -> None:
    stack = build_stack(pg_engine, tmp_path)
    state = stack.verified(stack.ready())
    assert len(stack.journal.receipts(stack.project, state.run, state.id)) == 1
    with pg_engine.begin() as connection:
        connection.execute(RECEIPTS.update().values(payload={"outcome": "satisfied"}))
    with pytest.raises(ToolError, match="VERIFICATION_RECEIPT_INTEGRITY_FAILED"):
        stack.journal.receipts(stack.project, state.run, state.id)


def test_builds_and_verifications_page_newest_first_within_one_project(
    pg_engine: Engine, tmp_path: Path
) -> None:
    stack = build_stack(pg_engine, tmp_path)
    runs = []
    for _ in range(3):
        state = stack.create()
        runs.append(str(state.grant.run))
        stack.builds.cancel(stack.project, state.grant.run, state.generation, uuid4())
    first = stack.store.runs(stack.project, None, 2)
    second = stack.store.runs(stack.project, first.cursor, 2)
    assert [item["id"] for item in (*first.items, *second.items)] == runs[::-1]
    assert second.cursor is None and first.items[0]["status"] == "cancelled"
    assert stack.store.runs(uuid4()).items == ()
    with pytest.raises(ToolError, match="BUILD_CURSOR_INVALID"):
        stack.store.runs(uuid4(), first.cursor)
    build = stack.ready()
    sessions = [str(stack.approved(build).id) for _ in range(3)]
    page = stack.journal.page(stack.project, build.grant.run, None, 2)
    rest = stack.journal.page(stack.project, build.grant.run, page.cursor, 2)
    assert [item["id"] for item in (*page.items, *rest.items)] == sessions[::-1]
    with pytest.raises(ToolError, match="BUILD_CURSOR_INVALID"):
        stack.journal.page(stack.project, build.grant.run, first.cursor)
    with pytest.raises(ToolError, match="BUILD_NOT_FOUND"):
        stack.journal.page(uuid4(), build.grant.run)


def alembic_config(engine: Engine) -> Config:
    root = Path(__file__).parents[2]
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "alembic"))
    return config


INDEX = "SELECT indexdef FROM pg_indexes WHERE indexname = 'uq_build_active_project'"


def test_migration_0046_round_trips_and_keeps_applied_or_timed_evidence(
    pg_engine: Engine, tmp_path: Path
) -> None:
    config = alembic_config(pg_engine)
    command.downgrade(config, "0045_background_jobs")
    with pg_engine.connect() as connection:
        assert "applied" not in connection.execute(text(INDEX)).scalar_one()
    command.upgrade(config, "head")
    stack = build_stack(pg_engine, tmp_path)
    state = stack.verified(stack.ready())
    command.downgrade(config, "0046_build_applied")
    with pg_engine.begin() as connection:
        connection.execute(text("UPDATE build_verification_receipts SET elapsed_ms = 5"))
    with pytest.raises(Exception, match="Refusing to discard retained evidence"):
        command.downgrade(config, "0045_background_jobs")
    with pg_engine.begin() as connection:
        connection.execute(text("UPDATE build_verification_receipts SET elapsed_ms = NULL"))
        connection.execute(text("UPDATE build_runs SET status = 'applied'"))
        assert "applied" in connection.execute(text(INDEX)).scalar_one()
    with pytest.raises(Exception, match="Refusing to discard retained evidence"):
        command.downgrade(config, "0045_background_jobs")
    with pg_engine.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM build_verification_receipts")) == 1
        assert connection.scalar(text("SELECT id FROM build_verifications")) == state.id
