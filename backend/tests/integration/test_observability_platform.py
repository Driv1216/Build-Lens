"""Disposable PostgreSQL only. The LangSmith transport is replaced before any dispatch."""

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import sessionmaker

from buildlens.api.main import create_app
from buildlens.application.tools import ToolError
from buildlens.application.trace_export import Dispatch, Preview
from buildlens.application.tracing import Episode, reservation_transition, span
from buildlens.core.config import Settings
from buildlens.domain.experiments import Arm, Assessment, Incident, Oracle, Promote, Register
from buildlens.infrastructure import langsmith_delivery
from buildlens.infrastructure.evaluation.failures import Failures
from buildlens.infrastructure.evaluation.platform import run_one
from buildlens.infrastructure.persistence import observability_schema as db
from buildlens.infrastructure.persistence.models import ProjectRecord

pytestmark = pytest.mark.integration
Context = tuple[UUID, SimpleNamespace]


@pytest.fixture
def context(pg_engine: Engine) -> Context:
    project = uuid4()
    settings = Settings(
        database_url=pg_engine.url.render_as_string(hide_password=False),
        observability_enabled=True,
        build_enabled=False,
        knowledge_enabled=False,
        build_operator_token="t" * 40,
        langsmith_export_enabled=True,
        langsmith_metadata_projects={str(project)},
        langsmith_api_key="test-only",
        langsmith_workspace=str(uuid4()),
        langsmith_project="isolated",
    )
    factory = sessionmaker(pg_engine)
    with factory.begin() as session:
        session.add(
            ProjectRecord(
                id=project,
                name="Observatory",
                root_path="/test-observatory",
                updated_at=datetime.now(UTC),
            )
        )
    return project, SimpleNamespace(session_factory=factory, settings=settings)


def retain(store: Failures, outcome: Literal["released", "reserved"]) -> UUID:
    episode = Episode(store.project)
    with episode.activate(), span("investigations.settle_runtime"):
        owner = episode.spans[0]["id"]
        episode.record(owner, "physical_stop", {"reported": False})
        reservation_transition(released=outcome == "released", generation=1)
        episode.record(owner, "result", {"outcome": outcome, "signals": ["reservation:" + outcome]})
    return store.trace(episode.finish())


def test_project_fences_promotion_execution_and_blinded_review(context: Context) -> None:
    project, state = context
    with state.session_factory.begin() as session:
        store = Failures(session, project)
        bad, good = retain(store, "released"), retain(store, "reserved")
        with pytest.raises(ToolError, match="RECORD_NOT_FOUND"):
            Failures(session, uuid4()).get(db.TRACES, bad)
        incident = store.open(
            Incident(
                trace=bad,
                event=0,
                symptom="premature_release",
                family="investigation",
                expected=Oracle(
                    required=["reservation:reserved"], forbidden=["reservation:released"]
                ),
            )
        )
        request = Promote(
            incident=incident, good=bad, name="physical_stop", rubric="a" * 64, cluster="runtime"
        )
        with pytest.raises(ToolError, match="REGRESSION_CONTROLS"):
            store.promote(request)
        request.good = good
        dataset = UUID(store.promote(request)["dataset"])
        plan = Register(
            dataset=dataset,
            arms=[Arm(name="failure"), Arm(name="control")],
            cutoff=50,
            environment="e" * 64,
        )
        run = store.register(plan)
        assert store.register(plan) == run
        before = store.get(db.EXPERIMENTS, run).fingerprint
    first = run_one(state, project, run, before)
    with pytest.raises(ToolError, match="STALE_EXPERIMENT"):
        run_one(state, project, run, before)
    with state.session_factory.begin() as session:
        store = Failures(session, project)
        packet = store.packet(UUID(first["id"]))
        assert not {"arm", "score", "oracle"}.intersection(packet)
        assessment = Assessment(
            trial=UUID(first["id"]),
            packet=packet["packet"],
            reviewer="A",
            decision="abstain",
            source="human",
            evidence=[packet["packet"]],
            rationale="The receipt is missing.",
        )
        store.assess(assessment)
        with pytest.raises(ToolError, match="STALE_ASSESSMENT"):
            store.assess(assessment)
        next_version = store.get(db.EXPERIMENTS, run).fingerprint
    run_one(state, project, run, next_version)
    with state.session_factory.begin() as session:
        store = Failures(session, project)
        result = store.analysis(run, None)
        assert result["decision"] == "descriptive"
        assert result["arms"]["failure"]["counts"] == {"fail": 1}
        assert result["arms"]["control"]["counts"] == {"pass": 1}


def test_export_timeout_never_blindly_retries(
    context: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, state = context
    calls = []

    def timeout(*args: object) -> None:
        calls.append(True)
        raise TimeoutError("credentials must never appear in records")

    monkeypatch.setattr(langsmith_delivery, "exchange", timeout)
    with state.session_factory.begin() as session:
        store = Failures(session, project)
        source = retain(store, "reserved")
        req = Preview(
            source=source,
            purpose="trace",
            workspace_reviewed=True,
            automations_reviewed=True,
            retention_and_cost_reviewed=True,
        )
        with pytest.raises(ToolError):
            langsmith_delivery.preview(
                store, state.settings.model_copy(update={"langsmith_metadata_projects": set()}), req
            )
        proposal = langsmith_delivery.preview(store, state.settings, req)
    command = Dispatch(export=UUID(proposal["id"]), digest=proposal["digest"], action="send")
    with pytest.raises(ToolError):
        langsmith_delivery.dispatch(state, project, command)
    command.action = "approve"
    langsmith_delivery.dispatch(state, project, command)
    assert not calls
    command.action = "send"
    assert langsmith_delivery.dispatch(state, project, command)["state"] == "unknown"
    with pytest.raises(ToolError):
        langsmith_delivery.dispatch(state, project, command)
    assert calls == [True]
    with state.session_factory.begin() as session:
        store = Failures(session, project)
        assert store.get(db.TRACES, source).payload["source"] == "observed"
        assert "credentials" not in str(store.get(db.EXPORTS, command.export).payload)


def test_paired_session_cannot_cross_project_or_enable_build(context: Context) -> None:
    project, state = context
    path = f"/api/v1/projects/{project}/observability"
    with TestClient(create_app(state.settings)) as client:
        assert client.get(path + "/records/traces").status_code == 401
        pair = client.post(
            "/api/v1/build-sessions/pair",
            json={"project": str(project)},
            headers={"Authorization": "Bearer " + "t" * 40},
        )
        activated = client.post(
            "/api/v1/build-sessions/activate", json={"code": pair.json()["code"]}
        )
        response = client.get(path + "/records/traces")
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert (
            client.get(path.replace(str(project), str(uuid4())) + "/records/traces").status_code
            != 200
        )
        assert client.post(path + "/retention", json={"days": 30}).status_code == 403
        headers = {"X-Build-CSRF": activated.json()["csrf"]}
        assert (
            client.post(path + "/retention", json={"days": 30}, headers=headers).status_code == 200
        )
        assert client.get(f"/api/v1/projects/{project}/builds").status_code != 200


def test_dataset_identity_survives_renaming_and_split_changes_are_rejected(
    context: Context,
) -> None:
    from buildlens.domain.experiments import Case, Revision

    project, state = context
    with state.session_factory.begin() as session:
        store = Failures(session, project)
        trace = retain(store, "reserved")
        example = Case(
            name="first",
            traces={"control": trace},
            cluster="c",
            stratum="s",
            oracle=Oracle(outcome="reserved"),
            provenance="c" * 64,
        )
        revision = Revision(
            name="baseline",
            family="investigation",
            split="development",
            rubric="a" * 64,
            cases=[example],
        )
        assert store.revision(revision) == store.revision(revision)
        example.name = "renamed"
        revision.split = "holdout"
        with pytest.raises(ToolError, match="SPLIT_LEAKAGE"):
            store.revision(revision)


def test_renewal_preserves_unknown_cursor_and_never_resends(
    context: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import timedelta

    from buildlens.domain.source import digest

    project, state = context
    monkeypatch.setattr(langsmith_delivery, "exchange", lambda *_: {"result": "unknown"})
    with state.session_factory.begin() as session:
        store = Failures(session, project)
        source = retain(store, "reserved")
        request = Preview(
            source=source,
            purpose="trace",
            workspace_reviewed=True,
            automations_reviewed=True,
            retention_and_cost_reviewed=True,
        )
        proposal = langsmith_delivery.preview(store, state.settings, request)
        assert langsmith_delivery.preview(store, state.settings, request)["id"] == proposal["id"]
    command = Dispatch(export=UUID(proposal["id"]), digest=proposal["digest"], action="approve")
    langsmith_delivery.dispatch(state, project, command)
    command.action = "send"
    langsmith_delivery.dispatch(state, project, command)
    with state.session_factory.begin() as session:
        store = Failures(session, project)
        row = store.get(db.EXPORTS, command.export, True)
        expired = {
            **row.payload["proposal"],
            "expires": (datetime.now(UTC) - timedelta(days=1)).isoformat(),
        }
        store.advance(db.EXPORTS, row, "unknown", proposal=expired, digest=digest(expired))
        replacement = langsmith_delivery.preview(store, state.settings, request)
        assert replacement["proposal"]["calls"] == proposal["proposal"]["calls"]
    command.action = "approve"
    command.digest = replacement["digest"]
    assert langsmith_delivery.dispatch(state, project, command)["state"] == "unknown"
    command.action = "send"
    with pytest.raises(ToolError, match="STATE_CONFLICT"):
        langsmith_delivery.dispatch(state, project, command)


def test_retention_refuses_a_stale_selection_and_never_removes_pins(context: Context) -> None:
    from datetime import timedelta

    from sqlalchemy import update

    project, state = context
    with state.session_factory.begin() as session:
        store = Failures(session, project)
        keep, remove = retain(store, "reserved"), retain(store, "released")
        session.execute(
            update(db.TRACES)
            .where(db.TRACES.c.project_id == project)
            .values(created_at=datetime.now(UTC) - timedelta(days=90))
        )
        initial = store.retention(30, None)
        store.pin(keep, "test")
        with pytest.raises(ToolError, match="RETENTION_SELECTION_CHANGED"):
            store.retention(30, initial["digest"])
        current = store.retention(30, None)
        assert store.retention(30, current["digest"])["selected"] == 1
        assert store.get(db.TRACES, keep)
        with pytest.raises(ToolError, match="RECORD_NOT_FOUND"):
            store.get(db.TRACES, remove)


def test_registered_local_judge_is_advisory_and_checks_packet(
    context: Context, pg_engine: Engine, tmp_path: Path
) -> None:
    from dataclasses import dataclass
    from threading import Lock

    from buildlens.domain.experiments import Case, Revision
    from buildlens.domain.processing import Chunk
    from buildlens.infrastructure.evaluation.relevance import Judge, judge_top
    from buildlens.infrastructure.runtime import retrieval_service
    from tests.semantic_support import CatalogStack

    (tmp_path / "logic.py").write_text("def subtotal(value):\n    return value * 2\n")
    stack = CatalogStack(pg_engine, tmp_path)
    snapshot = stack.prepared()
    project, state = stack.project.id, context[1]

    @dataclass
    class Contract:
        revision: str = "frozen"

    class Local:
        contract = Contract()

        def score(self, query: str, chunks: list[Chunk], timeout: float) -> list[SimpleNamespace]:
            return [SimpleNamespace(chunk_id=chunks[0].id, score=0.1, exclusion_reason=None)]

    state.reranker_runtime = SimpleNamespace(provider=Local(), lock=Lock())
    state.processing_lock = Lock()
    state.embedding_runtime = SimpleNamespace()
    result = retrieval_service(state).search(project, snapshot.id, "lexical", "subtotal", top_k=1)
    target = str(result.hits[0].chunk.id)
    example = Case(
        name="subtotal",
        cluster="calc",
        stratum="functions",
        query="subtotal",
        snapshot=snapshot.id,
        provenance="1" * 64,
        oracle=Oracle(required=[target]),
    )
    with state.session_factory.begin() as session:
        store = Failures(session, project)
        dataset = store.revision(
            Revision(
                name="math",
                family="retrieval",
                split="calibration",
                rubric="f" * 64,
                cases=[example],
            )
        )
        run = store.register(
            Register(
                dataset=dataset,
                arms=[Arm(name="a", mode="lexical")],
                cutoff=1,
                environment="c" * 64,
                relevance_threshold=0.6,
            )
        )
        fingerprint = store.get(db.EXPERIMENTS, run).fingerprint
    trial = UUID(run_one(state, project, run, fingerprint)["id"])
    with state.session_factory.begin() as session:
        packet = Failures(session, project).packet(trial)
    with pytest.raises(ToolError, match="REVIEW_BINDING_INVALID"):
        judge_top(state, project, Judge(trial=trial, packet="b" * 64))
    verdict = judge_top(state, project, Judge(trial=trial, packet=packet["packet"]))
    assert verdict["decision"] == "fail" and verdict["advisory"]
    with state.session_factory.begin() as session:
        summary = Failures(session, project).analysis(run, verdict["judge"])
        assert summary["arms"]["a"]["counts"]["pass"] == 1
        assert not summary["calibration"]["eligible_for_advisory_use"]


def test_diagnostic_capacity_preserves_native_evidence_and_other_projects(context: Context) -> None:
    from buildlens.infrastructure.trace_writer import TraceWriter

    project, state = context
    other = uuid4()
    with state.session_factory.begin() as session:
        session.add(
            ProjectRecord(
                id=other,
                name="Second project",
                root_path="/other-observatory",
                updated_at=datetime.now(UTC),
            )
        )
        first = retain(Failures(session, project), "reserved")
    writer = TraceWriter(state.settings.database_url, limit=1)
    try:
        extra = Episode(project)
        with extra.activate(), span("http.request"):
            pass
        admitted = Episode(other)
        with admitted.activate(), span("http.request"):
            pass
        writer.submit(project, extra.finish())
        writer.submit(other, admitted.finish())
        writer.queue.join()
        assert writer.capacity_drops == 1 and writer.saved == 1 and not writer.failed
    finally:
        writer.close()
    with state.session_factory.begin() as session:
        assert Failures(session, project).get(db.TRACES, first)
        assert Failures(session, other).get(db.TRACES, admitted.id)
        with pytest.raises(ToolError, match="RECORD_NOT_FOUND"):
            Failures(session, project).get(db.TRACES, extra.id)


def test_delivered_trace_feedback_is_append_only_and_never_rewrites_native_evidence(
    context: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, state = context
    feedback_id = str(uuid4())
    scores = iter([0.5, 0.5, 0.9])

    def exchange(settings: Settings, job: dict[str, Any], action: str) -> dict[str, Any]:
        if action == "feedback":
            return dict(
                result="read",
                feedback=[
                    dict(
                        id=feedback_id,
                        key="groundedness",
                        run=job["call"]["body"]["id"],
                        score=next(scores),
                        authority="external_advisory",
                    )
                ],
            )
        return dict(result="acknowledged")

    monkeypatch.setattr(langsmith_delivery, "exchange", exchange)
    with state.session_factory.begin() as session:
        store = Failures(session, project)
        trace = retain(store, "reserved")
        before = store.get(db.TRACES, trace).fingerprint
        record = langsmith_delivery.preview(
            store,
            state.settings,
            Preview(
                source=trace,
                purpose="trace",
                workspace_reviewed=True,
                automations_reviewed=True,
                retention_and_cost_reviewed=True,
            ),
        )
    command = Dispatch(export=UUID(record["id"]), digest=record["digest"], action="approve")
    langsmith_delivery.dispatch(state, project, command)
    command.action = "send"
    delivery = langsmith_delivery.dispatch(state, project, command)
    assert delivery["state"] == "delivered"
    command.cursor = delivery["cursor"]
    command.action = "feedback"
    for _ in range(3):
        langsmith_delivery.dispatch(state, project, command)
    with state.session_factory.begin() as session:
        store = Failures(session, project)
        assert store.get(db.TRACES, trace).fingerprint == before
        assert len(session.execute(store.query(db.FEEDBACK)).all()) == 2
