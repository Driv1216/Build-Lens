"""Retention uses disposable PostgreSQL databases and synthetic evidence only."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

from buildlens.infrastructure.persistence.retention import Retention, RetentionError

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def isolated_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BUILDLENS_SKILL_ARTIFACT_ROOT", str(tmp_path / "skills"))
    monkeypatch.setenv("BUILDLENS_BUILD_WORKSPACE_ROOT", str(tmp_path / "workspaces"))


def _cache(engine: Engine) -> None:
    with engine.begin() as db:
        project = uuid4()
        db.execute(
            text("""INSERT INTO projects(id,name,root_path,updated_at)
            VALUES (:project,'fixture','/synthetic',now())"""),
            {"project": project},
        )
        db.execute(
            text("""INSERT INTO embedding_vector_cache
            SELECT :project, repeat('a',64), repeat('b',64), 2, '[1,0]', 1,
                now() - interval '35 days'"""),
            {"project": project},
        )
        db.execute(
            text("""INSERT INTO background_workers(id, classes,version,stopped_at,seen_at)
            VALUES (gen_random_uuid(),'{database}','1',now() - interval '35 days',
            now() - interval '35 days')""")
        )


def test_review_atomicity_and_refusal(pg_engine: Engine, tmp_path: Path) -> None:
    _cache(pg_engine)
    store = Retention(pg_engine)
    report = store.report()
    assert report["reclaimable_rows"] == 2
    with pg_engine.connect() as db:
        assert not db.scalar(text("SELECT count(*) FROM retention_plans"))
    plan = store.plan(30)
    key = plan["digest"]
    assert len(plan["remove"]) == 2
    with pytest.raises(RetentionError, match="CONFIRM"):
        store.apply(key, confirm=False, output_dir=tmp_path)
    with pytest.raises(RetentionError, match="UNKNOWN_PLAN"):
        store.apply("0" * 64, confirm=True, output_dir=tmp_path)
    with pg_engine.begin() as db:
        db.execute(text("UPDATE embedding_vector_cache SET embedding='[0,1]'"))
    with pytest.raises(RetentionError, match="CHANGED"):
        store.apply(key, confirm=True, output_dir=tmp_path)
    plan = store.plan(30)
    key = plan["digest"]
    with pg_engine.begin() as db:
        db.execute(text("LOCK TABLE background_jobs IN ROW EXCLUSIVE MODE"))
        with pytest.raises(RetentionError, match="BUSY"):
            store.apply(key, confirm=True, output_dir=tmp_path)
    with pg_engine.begin() as db:
        db.execute(
            text("""SELECT pg_advisory_xact_lock(
            hashtextextended('buildlens.lock:processing',0))""")
        )
        with pytest.raises(RetentionError, match="BUSY"):
            store.apply(key, confirm=True, output_dir=tmp_path)
    receipt = store.apply(key, confirm=True, output_dir=tmp_path)
    assert receipt["removed"] == plan["remove"]
    assert store.apply(key, confirm=True, output_dir=tmp_path) == receipt
    assert list(tmp_path.glob("*.dump"))
    with pg_engine.connect() as db:
        assert not db.scalar(text("SELECT count(*) FROM embedding_vector_cache"))
        assert not db.scalar(text("SELECT count(*) FROM background_workers"))
        assert db.scalar(text("SELECT count(*) FROM retention_tombstones")) == 1
        with pytest.raises(DBAPIError, match="append-only"):
            db.execute(text("DELETE FROM retention_tombstones"))


def test_unclassified_schema_refused(pg_engine: Engine) -> None:
    store = Retention(pg_engine)
    store.report()
    with pg_engine.begin() as db:
        db.execute(text("CREATE TABLE unknown_links (payload jsonb)"))
    with pytest.raises(RetentionError, match="UNCLASSIFIED"):
        store.plan(30)
    with pg_engine.begin() as db:
        db.execute(text("DROP TABLE unknown_links"))
        db.execute(
            text("""ALTER TABLE background_workers ADD FOREIGN KEY (id)
            REFERENCES flow_runs(id) ON DELETE CASCADE""")
        )
    with pytest.raises(RetentionError, match="UNCLASSIFIED"):
        store.plan(30)


def test_flow_integrity_citations_and_remaining_runs(pg_engine: Engine, tmp_path: Path) -> None:
    from dataclasses import replace

    from buildlens.application.flow_builder import build_flow
    from tests.flow_support import FlowStack

    stack = FlowStack(pg_engine, tmp_path / "repo", {"main.py": "def add(a,b):\n    return a+b\n"})
    active = stack.build()
    evidence, _ = stack.evidence.select(stack.project_id, stack.snapshot_id, None)
    build = build_flow(
        stack.store.load_input(
            evidence,
            active.catalog_run_id,
            active.catalog_digest,
            active.architecture_run_id,
            active.architecture_graph_digest,
        )
    )

    def stale() -> UUID:
        key = uuid4()
        assert stack.store.publish(replace(active, id=key), build).superseded
        return key

    free, pinned, cited, latest = stale(), stale(), stale(), stale()
    store = Retention(pg_engine)
    before = store.plan(0)
    assert {r["id"] for r in before["remove"]} == {str(free), str(pinned), str(cited)}
    run = stack.store.run(stack.project_id, stack.snapshot_id, pinned)
    assert run
    stack.store.pin(run, "1" * 64, {}, {})
    with pytest.raises(RetentionError, match="PLAN_CHANGED"):
        store.apply(before["digest"], confirm=True, output_dir=tmp_path)
    before = store.plan(0)
    with pg_engine.begin() as db:
        _insert_consumers(db, stack.project_id, stack.snapshot_id, cited)
        dataset = uuid4()
        db.execute(
            text("""INSERT INTO evaluation_revisions(project_id,id,payload,fingerprint,family)
            VALUES (:project,:dataset,'{}',repeat('a',64),'fixture')"""),
            {"project": stack.project_id, "dataset": dataset},
        )
        for name, field, value in [
            ("evaluation_experiments", "dataset", dataset),
            ("evaluation_members", "dataset", dataset),
            ("memory_entries", "head", uuid4()),
            ("observability_exports", "state", "stored"),
        ]:
            extra = {
                "evaluation_experiments": (",state", ",'stored'"),
                "evaluation_members": (",identity_digest,split", ",repeat('d',64),'frozen'"),
                "memory_entries": (",category,visibility", ",'fact','project'"),
                "observability_exports": (",purpose", ",'observation'"),
            }[name]
            db.execute(
                text(f"""INSERT INTO {name}(project_id,id,payload,fingerprint,{field}{extra[0]})
                VALUES (:project,gen_random_uuid(),CAST(:payload AS jsonb),repeat('b',64),
                :value{extra[1]})"""),
                {
                    "project": stack.project_id,
                    "value": value,
                    "payload": json.dumps({"label": [{"source": "native:" + str(cited)}]}),
                },
            )
    with pytest.raises(RetentionError, match="PLAN_CHANGED"):
        store.apply(before["digest"], confirm=True, output_dir=tmp_path)
    plan = store.plan(0)
    assert [r["id"] for r in plan["remove"]] == [str(free)]
    kept = {r["id"]: r["reasons"] for r in plan["keep"]}
    assert "flow_trace_records" in kept[str(pinned)]
    assert {
        "evaluation_members",
        "evaluation_experiments",
        "memory_entries",
        "observability_exports",
        "engineering_plan_approvals",
        "engineering_plan_revisions",
        "investigations",
        "build_runs",
        "build_events",
        "build_verifications",
        "build_verification_receipts",
        "native_tool_receipts",
        "review_runs",
        "review_audit_events",
        "skill_packages",
    } <= set(kept[str(cited)])
    assert "latest_revision" in kept[str(latest)]
    assert "latest_snapshot" in kept[str(stack.snapshot_id)]
    assert "main.py" not in json.dumps(plan)
    with pg_engine.begin() as db:
        db.execute(
            text("UPDATE flow_nodes SET label='corrupt' WHERE flow_run_id=:id"), {"id": free}
        )
        from datetime import UTC, datetime

        from buildlens.infrastructure.persistence.retention import _review

        changed, _ = _review(db, datetime.now(UTC))
        assert not changed["remove"]
        assert any("integrity_failed" in item["reasons"] for item in changed["keep"])
        db.rollback()
    store.apply(plan["digest"], confirm=True, output_dir=tmp_path)
    with pg_engine.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM evaluation_members")) == 1
        assert db.scalar(text("SELECT count(*) FROM evaluation_experiments")) == 1
        assert db.scalar(text("SELECT count(*) FROM flow_trace_records")) == 1
        for name in (
            "engineering_plan_approvals",
            "review_audit_events",
            "native_tool_receipts",
            "build_verification_receipts",
        ):
            assert db.scalar(text(f"SELECT count(*) FROM {name}")) == 1
    runs, total = stack.store.history(stack.project_id, stack.snapshot_id, 20, 0)
    assert total == 4
    for remaining in runs:
        assert stack.store.integrity(remaining)["verified"]
    assert stack.store.active(stack.project_id, stack.snapshot_id) == active


def test_interrupted_batch_and_concurrent_writer(
    pg_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    from buildlens.infrastructure.persistence import retention

    _cache(pg_engine)
    store = Retention(pg_engine)
    plan = store.plan(30)
    delete = retention._delete

    def interrupt(db: Connection, item: retention.Record) -> None:
        delete(db, item)
        with pg_engine.connect() as other:
            with pytest.raises(DBAPIError, match="could not obtain lock"):
                other.execute(text("LOCK TABLE evaluation_members IN ROW EXCLUSIVE MODE NOWAIT"))
        raise KeyboardInterrupt()

    with monkeypatch.context() as patch:
        patch.setattr(retention, "_delete", interrupt)
        with pytest.raises(KeyboardInterrupt):
            store.apply(plan["digest"], confirm=True, output_dir=tmp_path)
    with pg_engine.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM retention_tombstones")) == 0
        assert db.scalar(text("SELECT count(*) FROM embedding_vector_cache")) == 1
    assert store.apply(plan["digest"], confirm=True, output_dir=tmp_path)["rows"] == 2


def test_cli_job_history_and_private_files(
    pg_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from buildlens.cli.main import app
    from buildlens.core.config import get_settings

    _cache(pg_engine)
    root = tmp_path / "skills"
    monkeypatch.setenv("BUILDLENS_SKILL_ARTIFACT_ROOT", str(root))
    get_settings.cache_clear()
    runner = CliRunner()
    with pg_engine.begin() as db:
        project = db.scalar(text("SELECT id FROM projects"))
        directory = root / str(project) / ("a" * 64)
        directory.mkdir(parents=True)
        (directory / "index.json").write_bytes(b"{}")
        (directory / "outside").symlink_to(tmp_path, target_is_directory=True)
        db.execute(
            text("""INSERT INTO background_jobs
            (project_id,id,kind,contract,class,payload,fingerprint,state,
            dependency_policy,expires_at,max_attempts)
            SELECT id,gen_random_uuid(),'test','test','database','{}',repeat('f',64),
            'ready','settled',now()+interval '1 hour',1 FROM projects""")
        )
    result = runner.invoke(app, ["storage", "report"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["reclaimable_rows"] == 0
    assert report["private_files"] == [
        {"project_id": str(project), "kind": "skill_quarantine", "bytes": 2, "files": 1}
    ]
    with pg_engine.begin() as db:
        db.execute(
            text("""UPDATE background_jobs SET state='cancelled',finished_at=now(),
            payload=jsonb_build_object('worker',(SELECT id FROM background_workers))""")
        )
    assert runner.invoke(app, ["storage", "plan"]).exit_code != 0
    plan = json.loads(runner.invoke(app, ["storage", "plan", "--older-than-days", "30"]).stdout)
    assert [item["table"] for item in plan["remove"]] == ["embedding_vector_cache"]
    assert "background_jobs" in plan["keep"][0]["reasons"]
    cmd = ["storage", "apply", plan["digest"], "--output-dir", str(tmp_path)]
    assert runner.invoke(app, cmd).exit_code == 1
    receipt = runner.invoke(app, [*cmd, "--confirm"])
    assert receipt.exit_code == 0, receipt.output
    assert json.loads(receipt.stdout)["rows"] == 1
    assert (directory / "index.json").read_bytes() == b"{}"
    with pg_engine.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM background_jobs")) == 1
        assert db.scalar(text("SELECT count(*) FROM background_workers")) == 1


def test_flow_reference_index_blocks_deletion(pg_engine: Engine, tmp_path: Path) -> None:
    from dataclasses import replace
    from datetime import UTC, datetime

    from buildlens.application.flow_builder import build_flow
    from buildlens.infrastructure.persistence.retention import _review
    from tests.flow_support import FlowStack

    stack = FlowStack(
        pg_engine,
        tmp_path / "repo",
        {"main.py": "def helper(a,b):\n    return a+b\ndef add(a,b):\n    return helper(a,b)\n"},
    )
    active = stack.build()
    evidence, _ = stack.evidence.select(stack.project_id, stack.snapshot_id, None)
    build = build_flow(
        stack.store.load_input(
            evidence,
            active.catalog_run_id,
            active.catalog_digest,
            active.architecture_run_id,
            active.architecture_graph_digest,
        )
    )
    stale_id = uuid4()
    assert stack.store.publish(replace(active, id=stale_id), build).superseded
    latest_id = uuid4()
    assert stack.store.publish(replace(active, id=latest_id), build).superseded

    store = Retention(pg_engine)
    baseline = store.plan(0)
    assert [r["id"] for r in baseline["remove"]] == [str(stale_id)]
    with pg_engine.connect() as db:
        assert (
            db.scalar(
                text("SELECT count(*) FROM flow_symbol_references WHERE flow_run_id=:id"),
                {"id": stale_id},
            )
            or 0
        ) >= 1

    mutations = [
        (
            "UPDATE flow_symbol_references SET sites = sites + 1 WHERE flow_run_id=:id",
            "damaged_symbol_row",
        ),
        (
            "UPDATE flow_reference_indexes SET unresolved = '{\"corrupt\": true}'::jsonb "
            "WHERE flow_run_id=:id",
            "damaged_index_header",
        ),
        (
            "UPDATE flow_reference_indexes SET index_digest = repeat('0', 64) "
            "WHERE flow_run_id=:id",
            "damaged_index_digest",
        ),
        (
            "DELETE FROM flow_symbol_references WHERE flow_run_id=:id",
            "missing_symbol_rows",
        ),
        (
            "DELETE FROM flow_reference_indexes WHERE flow_run_id=:id",
            "missing_index",
        ),
    ]
    for sql, label in mutations:
        with pg_engine.begin() as db:
            changed = db.execute(text(sql), {"id": stale_id})
            assert changed.rowcount >= 1, label
            review, _ = _review(db, datetime.now(UTC))
            assert not review["remove"], label
            kept = {r["id"]: r["reasons"] for r in review["keep"]}
            assert "integrity_failed" in kept[str(stale_id)], label
            db.rollback()

    with pg_engine.begin() as db:
        db.execute(
            text("DELETE FROM flow_reference_indexes WHERE flow_run_id=:id"), {"id": stale_id}
        )
    with pytest.raises(RetentionError, match="PLAN_CHANGED"):
        store.apply(baseline["digest"], confirm=True, output_dir=tmp_path)


def _insert_consumers(db: Connection, project: UUID, snapshot: UUID, cited: UUID) -> None:
    from buildlens.infrastructure.persistence.models import Base

    plan, revision, run, session = uuid4(), uuid4(), uuid4(), uuid4()
    payload = {"nested": {"source": cited.hex.upper()}}
    fingerprint = "f" * 64

    def put(table_name: str, /, **fields: object) -> None:
        table = Base.metadata.tables[table_name]
        db.execute(table.insert().values(project_id=project, **fields))

    put("engineering_plans", id=plan, state=payload)
    put(
        "engineering_plan_revisions",
        id=revision,
        plan_id=plan,
        snapshot_id=snapshot,
        payload=payload,
        payload_digest=fingerprint,
    )
    put("engineering_plan_approvals", plan_id=plan, revision_id=revision, revision_digest=cited.hex)
    put("investigations", id=uuid4(), snapshot_id=snapshot, state=payload)
    put("native_tool_receipts", id=uuid4(), snapshot_id=snapshot, payload=payload)
    put(
        "build_runs",
        id=run,
        plan_id=plan,
        revision_id=revision,
        generation=1,
        state=payload,
        state_digest=fingerprint,
        status="applied",
    )
    put(
        "build_events",
        run_id=run,
        generation=1,
        request_id=uuid4(),
        action="applied",
        command_digest=fingerprint,
        state=payload,
        state_digest=fingerprint,
    )
    put("build_verifications", run_id=run, id=session, state=payload, state_digest=fingerprint)
    put(
        "build_verification_receipts",
        run_id=run,
        session_id=session,
        id=uuid4(),
        payload=payload,
        payload_digest=fingerprint,
    )
    put(
        "review_runs",
        id=uuid4(),
        payload=payload,
        fingerprint=fingerprint,
        request_id=uuid4(),
        origin="build",
        comparison_digest=fingerprint,
        state="completed",
        revision=1,
    )
    put(
        "review_audit_events",
        id=uuid4(),
        payload=payload,
        fingerprint=fingerprint,
        action="read",
        decision="recorded",
    )
    put(
        "skill_packages",
        id=uuid4(),
        payload=payload,
        fingerprint=fingerprint,
        source="project",
        namespace="project",
        name="fixture",
        revision=1,
    )
