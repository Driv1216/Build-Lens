"""No provider credentials or network are required."""

import asyncio
import json
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, Self
from uuid import UUID, uuid4

import pytest
from starlette.types import Message, Receive, Scope, Send

from buildlens.application.observation import emit, observing
from buildlens.application.tools import ToolError
from buildlens.application.trace_export import experiment_runs, native_runs, otlp
from buildlens.application.tracing import Episode, link, metered, span, traced
from buildlens.domain.telemetry import Tariff, decompose, price
from buildlens.infrastructure import langsmith_delivery as delivery


def test_overlapping_and_outliving_children_are_clipped_once() -> None:
    rows: list[dict[str, Any]] = [
        dict(id="a", parent=None, offset_ns=0, duration_ns=60),
        dict(id="b", parent="a", offset_ns=10, duration_ns=20),
        dict(id="c", parent="a", offset_ns=20, duration_ns=19),
        dict(id="d", parent="a", offset_ns=50, duration_ns=22),
    ]
    decompose(rows)
    assert rows[0]["exclusive_ns"] == 21
    rows[1]["duration_ns"] = None
    decompose(rows)
    assert rows[0]["exclusive_ns"] is None


def test_unknown_usage_and_cached_reasoning_subsets() -> None:
    tariff = Tariff(
        revision="2026", input_usd_per_million=2, cached_usd_per_million=1, output_usd_per_million=8
    )
    cost = price(dict(input=100, output=20, cached=50, reasoning=18), tariff)
    assert cost is not None and Decimal(cost) == Decimal("0.00031")
    for usage in [
        dict(input=100, output=1),
        dict(input=2, output=1, cached=3),
        dict(input=1, output=2, cached=0, reasoning=3),
    ]:
        assert price(usage, tariff) is None
    assert price({}, None) is None


def test_context_propagation_failure_and_sealing() -> None:
    class BrokenObserver:
        def record(self, stage: str, value: object) -> None:
            raise RuntimeError("observer unavailable")

        def unavailable(self, stage: str) -> None:
            raise RuntimeError("observer unavailable")

    @traced("worker")
    def read(run: UUID) -> None:
        emit("generation_evidence", "do not persist this prompt")
        raise ValueError("sensitive failure")

    async def episode() -> str:
        item = Episode(uuid4())
        key = uuid4()
        with item.activate(), span("parent"), observing(BrokenObserver()):
            with pytest.raises(ValueError, match="sensitive failure"):
                await asyncio.to_thread(read, key)
        data = item.finish()
        assert data["events"][0]["attributes"]["id"] == str(key)
        assert data["spans"][1]["parent"] == data["spans"][0]["id"]
        assert data["spans"][1]["error"] == "ValueError"
        assert "sensitive failure" not in json.dumps(data)
        assert "do not persist" not in json.dumps(data)
        before = json.dumps(data)
        item.record("late", "result", {"outcome": "late"})
        assert json.dumps(data) == before
        assert isinstance(data["trace_id"], str)
        return data["trace_id"]

    async def both() -> tuple[str, str]:
        first, second = await asyncio.gather(episode(), episode())
        return first, second

    assert len(set(asyncio.run(both()))) == 2


def test_capture_limit_is_explicit_and_cannot_be_exported_as_complete() -> None:
    episode = Episode(uuid4())
    with episode.activate(), span("root"):
        for _ in range(513):
            emit("generation_evidence", "secret")
    data = episode.finish()
    assert data["lost"] == 1 and len(data["events"]) == 512
    assert data["spans"][0]["exclusive_ns"] is None
    with pytest.raises(ToolError, match="TRACE_INCOMPLETE"):
        native_runs(data, uuid4(), "test")


def test_synthetic_langsmith_and_otel_hierarchy_excludes_native_evidence() -> None:
    episode = Episode(uuid4())
    native = uuid4()
    with episode.activate(), span("root"):
        with span("openai.generate"):
            link("workflow", native)
            metered(
                "openai",
                SimpleNamespace(model="private-model"),
                SimpleNamespace(input_tokens=12, output_tokens=4),
            )
            emit("validated_answer", "secret answer")
    data = episode.finish()
    ns = uuid4()
    runs = native_runs(data, ns, "observations")
    root, child = [r["body"] for r in runs]
    assert child["trace_id"] == child["parent_run_id"] == root["id"]
    assert child["dotted_order"].startswith(root["dotted_order"] + ".")
    assert child["usage_metadata"]["total_tokens"] == 16
    export = otlp(data, ns, "observations")
    spans = export[0]["body"]["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert spans[1]["parentSpanId"] == spans[0]["spanId"]
    for value in [
        str(native),
        str(episode.project),
        data["trace_id"],
        "private-model",
        "secret answer",
    ]:
        assert value not in json.dumps([runs, export])


def test_experiment_export_binds_examples_and_omits_unresolved_scores() -> None:
    run = dict(
        contract=dict(
            registration=dict(arms=[dict(name="private-arm")], repeats=2),
            dataset_digest="a" * 64,
            scorer="test",
        )
    )
    rows = [
        dict(
            case="secret-case",
            arm="private-arm",
            repeat=i,
            state="scored",
            recorded_at="2026-01-01T00:00:00+00:00",
            score=dict(verdict=v),
        )
        for i, v in enumerate(["review", "fail"])
    ]
    calls = experiment_runs(uuid4(), run, rows)
    assert [c["path"] for c in calls] == [
        "/datasets",
        "/examples",
        "/sessions",
        "/runs",
        "/runs",
        "/feedback",
    ]
    assert calls[3]["body"]["reference_example_id"] == calls[1]["body"]["id"]
    assert calls[-1]["body"]["score"] == 0
    assert calls[-1]["body"]["extend_trace_retention"] is False
    assert "private-arm" not in json.dumps(calls)
    assert "secret-case" not in json.dumps(calls)


def test_detached_job_outlives_request_and_keeps_a_separate_parent_link() -> None:
    from buildlens.application.tracing import separate_episode

    class Sink:
        def __init__(self) -> None:
            self.rows: list[tuple[UUID, dict[str, Any]]] = []

        def submit(self, project: UUID, data: dict[str, Any]) -> None:
            self.rows.append((project, data))

    async def run() -> None:
        sink = Sink()
        parent = Episode(uuid4())
        release = asyncio.Event()
        started = asyncio.Event()

        async def detached() -> None:
            with separate_episode(sink, parent.project, "runtime.job"):
                started.set()
                await release.wait()
                with span("runtime_journal.record"):
                    link("operation", uuid4())

        with parent.activate(), span("http.request"):
            task = asyncio.create_task(detached())
            await started.wait()
        sealed = parent.finish()
        before = json.dumps(sealed)
        release.set()
        await task
        assert before == json.dumps(sealed)
        project, child = sink.rows[0]
        assert project == parent.project
        assert child["trace_id"] != parent.id.hex
        assert child["events"][0]["attributes"]["id"] == str(parent.id)
        assert child["spans"][-1]["status"] == "returned"
        assert not child["gaps"]

    asyncio.run(run())


def test_diagnosis_keeps_unpaired_release_distinct_from_measured_violation() -> None:
    from buildlens.application.diagnosis import inspect_trace

    def report(transition: bool) -> dict[str, Any]:
        episode = Episode(uuid4())
        with episode.activate(), span("investigations.settle_runtime"):
            owner = episode.spans[0]["id"]
            episode.record(owner, "physical_stop", {"reported": False})
            if transition:
                episode.record(owner, "reservation_transition", {"released": True})
            episode.record(owner, "result", {"outcome": "released"})
        return inspect_trace(episode.finish())

    assert report(False)["findings"][0]["classification"] == "observation"
    assert report(True)["findings"][0]["code"] == "premature_release"
    assert report(True)["attribution"] == "unresolved"


def test_reproduced_failure_and_first_supported_divergence_are_not_causation() -> None:
    from buildlens.application.diagnosis import inspect_trace
    from buildlens.application.experiments import project_trace

    episode = Episode(uuid4())
    with episode.activate(), span("runtime_variants.run"):
        with span("runtime_localization.first_divergence"):
            episode.record(
                episode.spans[-1]["id"],
                "result",
                {
                    "outcome": "observed_divergence",
                    "signals": ["first_supported", "attribution:unresolved"],
                },
            )
        episode.record(
            episode.spans[0]["id"],
            "result",
            {
                "outcome": "same_failure_reproduced",
                "signals": ["attribution:unresolved"],
            },
        )
    trace = episode.finish()
    assert inspect_trace(trace)["attribution"] == "unresolved"
    projected = project_trace(trace, "diagnosis")
    assert {
        "check:observed_divergence",
        "check:same_failure_reproduced",
        "attribution:unresolved",
        "first_supported",
    } <= set(projected["items"])


def test_usage_coverage_and_external_feedback_exclude_native_echoes() -> None:
    from buildlens.application.observability_metrics import external_scores, recent

    episode = Episode(uuid4())
    with episode.activate(), span("ask.ask"):
        with span("gemini.generate"):
            metered(
                "gemini",
                SimpleNamespace(model_version="unknown"),
                SimpleNamespace(prompt_token_count=10, candidates_token_count=2),
            )
    result = recent([episode.finish()])
    assert result["estimated_usd"] is None
    assert result["unpriced_attempts"] == 1
    calls = [
        dict(path="/runs", body=dict(id="a")),
        dict(path="/runs", body=dict(id="b")),
        dict(path="/feedback", body=dict(id="echo")),
    ]
    feedback = [
        dict(id=i, run="a", key="correctness", score=s)
        for i, s in [("echo", 1), ("amended", 0), ("amended", 1), ("review", 0.5)]
    ]
    scores = external_scores(calls, feedback)
    assert scores["conflicting_feedback"] == 1
    assert scores["metrics"]["correctness"] == {"runs": 1, "mean": 0.5, "missing": 1}


def test_partial_otel_response_is_terminal_and_no_redirects_are_followed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from buildlens.core.config import Settings

    settings = Settings(
        langsmith_api_key="local-placeholder",
        langsmith_workspace=str(uuid4()),
        langsmith_project="test",
        langsmith_export_enabled=True,
    )
    job = dict(
        call={"path": "/otel/v1/traces", "body": {"resourceSpans": []}},
        target=delivery.destination(settings),
    )
    contacts = []

    class Receiver:
        status = 200

        def __init__(self, host: str, timeout: float) -> None:
            contacts.append(host)
            self.message = b'{"partialSuccess":{"rejectedSpans":"1"}}'

        def request(
            self, method: str, path: str, body: bytes | None, headers: dict[str, str]
        ) -> None:
            assert method == "POST" and path == "/otel/v1/traces"

        def getresponse(self) -> Self:
            return self

        def read1(self, size: int) -> bytes:
            data, self.message = self.message, b""
            return data

        def close(self) -> None:
            pass

    monkeypatch.setattr(delivery, "HTTPSConnection", Receiver)
    assert delivery.exchange(settings, job, "send")["result"] == "partial"
    Receiver.status = 307
    assert delivery.exchange(settings, job, "send")["result"] == "unknown"
    assert contacts == ["api.smith.langchain.com"] * 2


def test_disclosure_requires_explicit_boolean_acknowledgements() -> None:
    from pydantic import ValidationError

    from buildlens.application.trace_export import Dispatch, Preview

    for value in (False, 1, "yes"):
        with pytest.raises(ValidationError):
            Preview(
                source=uuid4(),
                purpose="trace",
                workspace_reviewed=value,
                automations_reviewed=True,
                retention_and_cost_reviewed=True,
            )
    with pytest.raises(ValidationError):
        Dispatch(export=uuid4(), digest="1" * 64, action="approve", limit=2)


def test_transport_input_cannot_set_trace_identity_or_leak_headers() -> None:
    from buildlens.api.trace_capture import Capture

    project = uuid4()
    provided = uuid4().hex
    rows: list[tuple[UUID, dict[str, Any]]] = []
    sent: list[Message] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        with span("context.build"):
            emit("generation_evidence", "hidden secret")
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"sensitive content"})

    async def receive() -> Message:
        raise AssertionError("Unexpected receive")

    async def send(message: Message) -> None:
        sent.append(message)

    state = SimpleNamespace(
        settings=SimpleNamespace(trace_tariffs={}),
        trace_writer=SimpleNamespace(submit=lambda p, d: rows.append((p, d))),
    )
    scope: Scope = {
        "type": "http",
        "method": "POST",
        "path": f"/api/v1/projects/{project}/snapshots/{uuid4()}/context",
        "headers": [
            (b"traceparent", f"00-{provided}-1234567891234567-01".encode()),
            (b"authorization", b"Bearer secret"),
        ],
        "app": SimpleNamespace(state=state),
    }
    asyncio.run(Capture(app)(scope, receive, send))
    assert rows[0][0] == project and rows[0][1]["trace_id"] != provided
    assert dict(sent[0]["headers"])[b"x-buildlens-trace-id"] == rows[0][1]["trace_id"].encode()
    assert "sensitive" not in json.dumps(rows[0][1]) and "secret" not in json.dumps(rows[0][1])


@pytest.mark.parametrize(
    ("expected", "actual"),
    [
        (1, True),
        (False, 0),
        (True, 1.0),
        (0.0, False),
        ("1", 1),
        ([1, 2], [2, 1]),
        ({"values": [1, {"valid": False}]}, {"values": [1, {"valid": 0}]}),
        ({"values": [1]}, {"values": [1, 2]}),
        ({"a": None}, {"b": None}),
        ({"a": 1}, {"a": 1, "extra": True}),
    ],
)
def test_reconciliation_rejects_different_json(expected: object, actual: object) -> None:
    assert not delivery.matches(expected, actual)
    assert not delivery.matches(actual, expected)


def test_reconciliation_matches_nested_json_independent_of_key_order() -> None:
    assert delivery.matches(
        {"name": "run", "values": [1, None, {"valid": False, "score": 0.5}]},
        {"values": [1, None, {"score": 0.5, "valid": False}], "name": "run"},
    )


def test_reconciliation_keeps_mismatched_delivery_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import MagicMock

    from buildlens.core.config import Settings

    settings = Settings(
        langsmith_api_key="local-placeholder",
        langsmith_workspace=str(uuid4()),
        langsmith_project="test",
        langsmith_export_enabled=True,
    )
    body = {"id": str(uuid4()), "scores": [1]}
    job = dict(call={"path": "/runs", "body": body}, target=delivery.destination(settings))
    connection = MagicMock()
    response = connection.return_value.getresponse.return_value
    response.status = 200
    response.read1.side_effect = [json.dumps({**body, "scores": [True]}).encode(), b""]
    monkeypatch.setattr(delivery, "HTTPSConnection", connection)
    assert delivery.exchange(settings, job, "reconcile") == {"result": "unknown"}
