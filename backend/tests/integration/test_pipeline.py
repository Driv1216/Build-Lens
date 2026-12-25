"""The onboarding pipeline end to end: HTTP, synchronous CLI and in-process worker."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from threading import Event
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from typer.testing import CliRunner

from buildlens.api.main import create_app
from buildlens.application.embeddings import EmbeddingRuntime
from buildlens.application.jobs import JobFailure
from buildlens.application.pipeline import run_stage
from buildlens.cli.jobs import build_worker
from buildlens.cli.main import app as cli
from buildlens.core.config import Settings, get_settings
from buildlens.domain.pipeline import STAGES
from buildlens.infrastructure.persistence import jobs
from buildlens.infrastructure.runtime import LocalRuntime, NativeServices, pipeline_service
from tests.flow_support import FLOW_REPOSITORY
from tests.integration.test_persistent_embeddings import DeterministicProvider
from tests.semantic_support import write

pytestmark = pytest.mark.integration
REQUIRED = [stage.name for stage in STAGES if not stage.optional]


@pytest.fixture
def settings(pg_engine: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[Settings]:
    monkeypatch.setenv("BUILDLENS_JOBS_ENABLED", "true")
    monkeypatch.setenv("BUILDLENS_JOB_POLL_SECONDS", "0.05")
    get_settings.cache_clear()
    yield get_settings()
    get_settings.cache_clear()


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as value:
        yield value


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    root.mkdir()
    write(root, FLOW_REPOSITORY)
    return root


def register(client: TestClient, root: Path) -> str:
    body = {"name": "shop", "root_path": str(root)}
    return str(client.post("/api/v1/projects", json=body).json()["id"])


def work(settings: Settings, provider: Any = None, classes: str | None = None) -> Any:
    runtime = LocalRuntime(settings)
    if provider is not None:
        runtime.embedding_runtime = EmbeddingRuntime(provider)
    try:
        return build_worker(settings, runtime, classes).run(Event(), once=True)
    finally:
        asyncio.run(runtime.close())


def planned(client: TestClient, base: str, **options: Any) -> dict[str, Any]:
    response = client.post(f"{base}/pipeline/plan", json=options)
    assert response.status_code == 200, response.text
    return dict(response.json())


def confirm(client: TestClient, base: str, plan: dict[str, Any], request: str) -> Any:
    return client.post(
        f"{base}/jobs/pipeline",
        json={
            "request": request,
            **{key: plan[key] for key in ("digest", "snapshot", "include_embeddings")},
        },
    )


def states(client: TestClient, base: str) -> dict[str, str]:
    return {s["stage"]: s["state"] for s in client.get(f"{base}/pipeline").json()["stages"]}


def test_confirmed_pipeline_runs_as_jobs_and_an_unchanged_repository_plans_nothing(
    client: TestClient, settings: Settings, repository: Path, pg_engine: Engine
) -> None:
    project = register(client, repository)
    base = f"/api/v1/projects/{project}"
    empty = client.get(f"{base}/pipeline").json()
    assert empty["snapshot"] is None and empty["next_stage"] == "snapshot"
    assert {s["state"] for s in empty["stages"]} == {"missing"} and not empty["ready"]

    plan = planned(client, base)
    assert plan["snapshot"] == "new" and plan["repository"] is None
    assert [s["stage"] for s in plan["stages"] if s["action"] == "run"] == REQUIRED
    request = str(uuid4())
    assert confirm(client, base, {**plan, "digest": "0" * 64}, request).status_code == 409
    accepted = confirm(client, base, plan, request)
    assert accepted.status_code == 202, accepted.text
    jobs = accepted.json()["jobs"]
    assert [j["state"] for j in jobs] == ["ready"] + ["blocked"] * 6
    assert jobs[0]["waiting_reason"] == "no_worker"
    assert confirm(client, base, plan, request).json()["jobs"] == jobs
    other = confirm(client, base, plan, str(uuid4()))
    assert other.status_code == 409 and other.json()["detail"]["code"] == "PIPELINE_ACTIVE"
    pending = client.get(f"{base}/pipeline").json()
    assert pending["active_group"] == request
    assert pending["stages"][1]["job"]["state"] == "blocked"

    summary = work(settings)
    assert (summary.succeeded, summary.failed, summary.lost) == (7, 0, 0)
    ready = client.get(f"{base}/pipeline").json()
    assert ready["ready"] and ready["next_stage"] is None and ready["active_group"] is None
    assert states(client, base) == {
        name: "fresh" if name in REQUIRED else ready["stages"][3]["state"]
        for name in (stage.name for stage in STAGES)
    }
    listed = client.get(f"{base}/jobs", params={"group": request}).json()["items"]
    assert {j["state"] for j in listed} == {"succeeded"}
    runs = {s["stage"]: s["run_id"] for s in ready["stages"]}
    for job in listed:
        own = job["result"]["references"][0]
        assert runs[own["stage"]] == own["id"]

    again = planned(client, base)
    assert again["runs"] == 0 and again["snapshot"] == "keep"
    assert again["repository"]["unchanged"] is True
    nothing = confirm(client, base, again, str(uuid4()))
    assert nothing.status_code == 202 and nothing.json()["jobs"] == []

    # Every stage published once: replaying the queue or replanning added no run.
    with pg_engine.connect() as connection:
        for table in (
            "project_versions",
            "structural_analyses",
            "processing_runs",
            "semantic_catalog_runs",
            "architecture_runs",
            "flow_evidence_runs",
            "flow_runs",
        ):
            assert connection.scalar(text(f"SELECT count(*) FROM {table}")) == 1, table

    (repository / "backend/app/extra.py").write_text("def added() -> int:\n    return 1\n")
    changed = planned(client, base)
    assert changed["snapshot"] == "new" and changed["runs"] == 7
    assert (changed["repository"]["added"], changed["repository"]["changed"]) == (1, 0)
    # Keeping the snapshot is a legitimate choice, and needs no repository read.
    assert planned(client, base, snapshot="keep")["runs"] == 0


def test_job_results_equal_the_synchronous_operations(
    client: TestClient, settings: Settings, repository: Path, pg_engine: Engine
) -> None:
    base = f"/api/v1/projects/{register(client, repository)}"
    confirm(client, base, planned(client, base), str(uuid4()))
    assert work(settings).succeeded == 7

    def digests() -> list[Any]:
        queries = (
            "SELECT content_manifest->>'digest' FROM project_versions",
            "SELECT summary FROM structural_analyses",
            "SELECT portable_digest FROM semantic_catalog_runs",
            "SELECT portable_digest FROM architecture_runs",
            "SELECT evidence_digest FROM flow_evidence_runs",
            "SELECT portable_digest FROM flow_runs",
        )
        with pg_engine.connect() as connection:
            return [
                [json.dumps(row[0], sort_keys=True) for row in connection.execute(text(query))]
                for query in queries
            ]

    first = digests()
    second = repository.parent / "copy"
    second.mkdir()
    write(second, FLOW_REPOSITORY)
    result = CliRunner().invoke(cli, ["onboard", str(second), "--yes"])
    assert result.exit_code == 0, result.output
    for one, both in zip(first, digests(), strict=True):
        assert len(both) == 2 and both == one * 2


def test_onboard_plans_confirms_runs_and_then_has_nothing_to_do(
    settings: Settings, repository: Path, pg_engine: Engine
) -> None:
    run = CliRunner()
    shown = run.invoke(cli, ["onboard", str(repository), "--plan"])
    assert shown.exit_code == 0 and "not registered" in shown.output
    with pg_engine.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM projects")) == 0
    declined = run.invoke(cli, ["onboard", str(repository)], input="n\n")
    assert declined.exit_code == 1 and "Run 7 stage(s)?" in declined.output
    done = run.invoke(cli, ["onboard", str(repository), "--yes"])
    assert done.exit_code == 0 and "flow" in done.output, done.output
    link = repository.parent / "link"
    link.symlink_to(repository)
    for path in (repository, link):
        again = run.invoke(cli, ["onboard", str(path), "--yes"])
        assert again.exit_code == 0 and "nothing to do" in again.output, again.output
    machine = run.invoke(cli, ["onboard", str(repository), "--plan", "--json"])
    assert json.loads(machine.output)["runs"] == 0


def test_embeddings_are_explicit_and_unavailable_ones_leave_the_rest_usable(
    client: TestClient, settings: Settings, repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = f"/api/v1/projects/{register(client, repository)}"
    client.app.state.embedding_runtime = EmbeddingRuntime(DeterministicProvider())
    plan = planned(client, base, include_embeddings=True)
    assert plan["runs"] == 8
    confirm(client, base, plan, str(uuid4()))
    # A slow machine could still be working on other jobs when a normal retry delay ends.
    monkeypatch.setattr(jobs, "_backoff", lambda attempt: 3600.0)
    failing = DeterministicProvider(fail_documents=True)
    summary = work(settings, failing)
    assert (summary.succeeded, summary.rescheduled) == (7, 1)
    now = states(client, base)
    assert now["embeddings"] == "missing" and now["flow"] == "fresh"
    waiting = client.get(f"{base}/jobs", params={"kind": "embeddings.prepare"}).json()["items"][0]
    assert (waiting["state"], waiting["error_code"]) == ("ready", "EMBEDDING_UNAVAILABLE")
    client.post(f"{base}/jobs/{waiting['id']}/cancel", json={"request": str(uuid4())})
    retry = planned(client, base, snapshot="keep", include_embeddings=True)
    assert retry["runs"] == 1
    confirm(client, base, retry, str(uuid4()))
    assert work(settings, DeterministicProvider()).succeeded == 1
    assert states(client, base)["embeddings"] == "fresh"


def test_moved_inputs_make_a_job_stale_instead_of_using_newer_evidence(
    client: TestClient, settings: Settings, repository: Path
) -> None:
    base = f"/api/v1/projects/{register(client, repository)}"
    assert CliRunner().invoke(cli, ["onboard", str(repository), "--yes"]).exit_code == 0
    ledger = client.get(f"{base}/pipeline").json()
    snapshot = ledger["snapshot"]["id"]
    runs = {s["stage"]: s["run_id"] for s in ledger["stages"]}

    def submit(payload: dict[str, Any]) -> dict[str, Any]:
        body = {"request": str(uuid4()), "payload": payload}
        response = client.post(f"{base}/jobs", json=body)
        assert response.status_code == 202, response.text
        return dict(response.json())

    pins = [{"stage": "structure", "id": runs["structure"]}]
    current = submit({"kind": "flow.evidence", "snapshot": snapshot, "expected_inputs": pins})
    replaced = client.post(f"{base}/snapshots/{snapshot}/structure", json={})
    assert replaced.status_code in {200, 201}, replaced.text
    stale_snapshot = submit({"kind": "snapshot.create", "expected_latest": str(uuid4())})
    foreign = submit({"kind": "flow.build", "snapshot": str(uuid4())})
    assert work(settings).failed == 3
    codes = {
        job["id"]: client.get(f"{base}/jobs/{job['id']}").json()["error_code"]
        for job in (current, stale_snapshot, foreign)
    }
    assert list(codes.values()) == ["JOB_INPUT_STALE", "JOB_INPUT_STALE", "SNAPSHOT_NOT_FOUND"]
    assert client.get(f"{base}/pipeline").json()["snapshot"]["id"] == snapshot


def test_processing_that_ran_before_structure_is_not_reported_as_ready(
    client: TestClient, settings: Settings, repository: Path
) -> None:
    """Audit P-09: such a run is natively fresh but misses every code file."""
    project = register(client, repository)
    base = f"/api/v1/projects/{project}"
    snapshot = client.post(f"{base}/snapshots", json={}).json()["id"]
    runtime = LocalRuntime(settings)
    try:
        services = NativeServices(runtime)
        try:
            services.processing.process(UUID(project), UUID(snapshot))
        except Exception:  # refused outright once processing requires structure
            assert states(client, base)["processing"] in {"missing", "stale"}
            return
        run_stage(services, "structure", UUID(project), UUID(snapshot), {}, lambda *_: None)
        assert states(client, base)["processing"] == "stale"
        run_stage(services, "processing", UUID(project), UUID(snapshot), {}, lambda *_: None)
        assert states(client, base)["processing"] == "fresh"
        with pytest.raises(JobFailure, match="JOB_INPUT_STALE"):
            run_stage(
                services, "catalog", UUID(project), UUID(snapshot),
                {"processing": uuid4()}, lambda *_: None,
            )  # fmt: skip
    finally:
        asyncio.run(runtime.close())


def test_a_failed_required_stage_stops_the_group_and_replanning_resumes(
    client: TestClient, settings: Settings, repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from buildlens.application.architecture import ArchitectureService
    from buildlens.application.architecture_builder import ArchitectureBuildError

    base = f"/api/v1/projects/{register(client, repository)}"
    confirm(client, base, planned(client, base), str(uuid4()))
    with monkeypatch.context() as patch:

        def broken(*_: object) -> None:
            raise ArchitectureBuildError("GRAPH_TOO_LARGE", "/secret/path")

        patch.setattr(ArchitectureService, "build", broken)
        summary = work(settings)
    assert (summary.succeeded, summary.failed) == (5, 1)
    jobs = {j["kind"]: j for j in client.get(f"{base}/jobs").json()["items"]}
    assert jobs["architecture.build"]["error_code"] == "GRAPH_TOO_LARGE"
    assert jobs["flow.build"]["state"] == "dependency_failed"
    plan = planned(client, base)
    assert [s["stage"] for s in plan["stages"] if s["action"] == "run"] == ["architecture", "flow"]
    confirm(client, base, plan, str(uuid4()))
    assert work(settings).succeeded == 2
    assert client.get(f"{base}/pipeline").json()["ready"]


def test_job_events_stream_disabled_gate_and_refusals(
    client: TestClient, settings: Settings, repository: Path
) -> None:
    base = f"/api/v1/projects/{register(client, repository)}"
    created = client.post(
        f"{base}/jobs",
        json={
            "request": str(uuid4()),
            "payload": {"kind": "snapshot.create", "expected_latest": None},
        },
    ).json()
    work(settings, classes="structural")
    job = f"{base}/jobs/{created['id']}"
    events = client.get(f"{job}/events").json()["items"]
    assert [e["kind"] for e in events] == ["submitted", "claimed", "progress", "settled"]
    stream = client.get(f"{job}/stream", params={"after": events[1]["sequence"]})
    assert stream.headers["content-type"].startswith("text/event-stream")
    assert stream.headers["cache-control"] == "no-store"
    assert stream.text.count("event: job-event") == 2 and stream.text.count("event: job\n") == 1
    resumed = client.get(f"{job}/stream", headers={"Last-Event-ID": str(events[-1]["sequence"])})
    assert "job-event" not in resumed.text and '"state":"succeeded"' in resumed.text
    assert client.get(f"/api/v1/projects/{uuid4()}/jobs/{created['id']}").status_code == 404
    assert client.get(f"/api/v1/projects/{uuid4()}/pipeline").status_code == 404
    unknown = client.post(
        f"{base}/jobs",
        json={"request": str(uuid4()), "payload": {"kind": "build.apply", "run": str(uuid4())}},
    )
    assert unknown.status_code == 422
    assert client.get("/api/v1/workers").json()["classes"][0]["running"] == 0

    settings.jobs_enabled = False
    refused = confirm(client, base, planned(client, base), str(uuid4()))
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "JOBS_DISABLED"
    assert client.get(f"{base}/pipeline").json()["jobs_enabled"] is False


def test_comparison_reports_removed_changed_and_uncompared_files(
    settings: Settings, repository: Path
) -> None:
    from buildlens.application.projects import CreateProjectCommand, ProjectService
    from buildlens.infrastructure.persistence.repositories import SqlAlchemyProjectRepository

    settings.fingerprint_max_file_bytes = 2_000
    (repository / "big.py").write_text("x = 1\n" * 1000)
    runtime = LocalRuntime(settings)
    try:
        with runtime.session_factory() as session:
            project = ProjectService(SqlAlchemyProjectRepository(session)).create(
                CreateProjectCommand("shop", str(repository))
            )
        snapshots = NativeServices(runtime).snapshots
        snapshots.create(project.id)
        same = NativeServices(runtime).snapshots.compare(project.id)
        assert same.unchanged and same.uncompared == 1
        plan, _ = pipeline_service(runtime).plan(project.id)
        assert plan.snapshot_choice == "keep"
        (repository / "backend/app/db.py").write_text("changed = True\n")
        (repository / "backend/app/service.py").unlink()
        moved = NativeServices(runtime).snapshots.compare(project.id)
        assert (moved.changed, moved.removed, moved.added) == (1, 1, 0)
        assert moved.reasons == ("CONTENT_CHANGED",)
        items, following = snapshots.page(project.id, 1, None)
        assert len(items) == 1 and following is None
    finally:
        asyncio.run(runtime.close())


def test_snapshot_listing_is_stable_paged_and_project_scoped(
    client: TestClient, repository: Path
) -> None:
    base = f"/api/v1/projects/{register(client, repository)}"
    created = [client.post(f"{base}/snapshots", json={}).json()["id"] for _ in range(3)]
    first = client.get(f"{base}/snapshots", params={"limit": 2}).json()
    assert [item["id"] for item in first["items"]] == created[:0:-1]
    assert [item["sequence"] for item in first["items"]] == [3, 2]
    second = client.get(f"{base}/snapshots", params={"cursor": first["next_cursor"]}).json()
    assert [item["id"] for item in second["items"]] == created[:1]
    assert second["next_cursor"] is None
    assert client.get(f"{base}/snapshots", params={"cursor": "x"}).status_code == 422
    assert client.get(f"/api/v1/projects/{uuid4()}/snapshots").status_code == 404


def test_workers_created_through_app_state_are_closed_on_shutdown(settings: Settings) -> None:
    """Audit P-07: a lazily created lab pool used to survive shutdown."""
    closed: list[str] = []

    class Pool:
        def close(self) -> None:
            closed.append("lab")

    with TestClient(create_app(settings)) as client:
        client.app.state.lab_workers = Pool()
    assert closed == ["lab"]
