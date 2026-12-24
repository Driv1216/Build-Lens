"""Pure pipeline planning and the closed job registry."""

from __future__ import annotations

from typing import Any, get_args
from uuid import uuid4

import pytest
from pydantic import TypeAdapter, ValidationError

from buildlens.application.job_handlers import SnapshotHandler, native_registry
from buildlens.application.jobs import JobRegistry, pipeline_requests
from buildlens.domain.jobs import (
    JobKind,
    JobPayload,
    JobRequest,
    ProjectBuild,
    SnapshotCreate,
)
from buildlens.domain.pipeline import (
    STAGES,
    PipelinePlan,
    StageName,
    StageObservation,
    plan_pipeline,
)

PROJECT, SNAPSHOT = uuid4(), uuid4()


def observed(**states: str) -> dict[StageName, StageObservation]:
    """Every stage fresh unless named."""
    return {
        stage.name: StageObservation(
            states.get(stage.name, "fresh"),  # type: ignore[arg-type]
            None if states.get(stage.name) in {"missing", "blocked"} else uuid4(),
        )
        for stage in STAGES
    }


def plan(choice: Any = "keep", *, embeddings: bool = False, **states: str) -> PipelinePlan:
    return plan_pipeline(
        PROJECT, SNAPSHOT, choice, observed(**states), include_embeddings=embeddings
    )


def test_an_unchanged_repository_plans_no_work() -> None:
    value = plan()
    assert value.to_run == () and value.executable
    assert pipeline_requests(value, uuid4()) == ()


@pytest.mark.parametrize(
    ("stale", "expected"),
    [
        ("structure", ("structure", "processing", "catalog", "architecture", "flow_evidence",
                       "flow")),
        ("processing", ("processing", "catalog", "architecture", "flow")),
        ("catalog", ("catalog", "architecture", "flow")),
        ("flow_evidence", ("flow_evidence", "flow")),
        ("flow", ("flow",)),
        ("embeddings", ()),
    ],
)  # fmt: skip
def test_a_stale_stage_reruns_exactly_what_captured_it(
    stale: str, expected: tuple[str, ...]
) -> None:
    states: Any = {stale: "stale"}
    assert plan(**states).to_run == expected


def test_embeddings_run_only_on_request_and_never_block_other_stages() -> None:
    assert "embeddings" not in plan("new").to_run
    assert "embeddings" in plan("new", embeddings=True).to_run
    blocked = plan_pipeline(
        PROJECT,
        SNAPSHOT,
        "keep",
        observed(embeddings="blocked", catalog="missing"),
        include_embeddings=True,
    )
    assert blocked.executable and blocked.to_run == ("catalog", "architecture", "flow")


def test_a_blocked_required_stage_blocks_what_follows_and_the_plan() -> None:
    value = plan(structure="blocked")
    assert not value.executable and value.to_run == ()
    assert {s.name for s in value.stages if s.action == "blocked"} == {
        "structure", "processing", "catalog", "architecture", "flow_evidence", "flow",
    }  # fmt: skip


def test_the_digest_binds_choices_and_authority_but_not_wording() -> None:
    states = observed(flow="stale")
    base = plan_pipeline(PROJECT, SNAPSHOT, "keep", states)
    assert base.digest == plan_pipeline(PROJECT, SNAPSHOT, "keep", dict(states)).digest
    moved = {**states, "catalog": StageObservation("fresh", uuid4())}
    others = (
        plan_pipeline(PROJECT, SNAPSHOT, "new", states),
        plan_pipeline(PROJECT, SNAPSHOT, "keep", states, include_embeddings=True),
        plan_pipeline(PROJECT, uuid4(), "keep", states),
        plan_pipeline(PROJECT, SNAPSHOT, "keep", moved),
    )
    assert base.digest not in {item.digest for item in others}
    with pytest.raises(ValueError):
        plan_pipeline(PROJECT, None, "keep", states)


def test_pipeline_jobs_pin_the_snapshot_and_every_input_seen_as_current() -> None:
    value, group = plan(catalog="stale"), uuid4()
    requests = {r.payload.kind: r for r in pipeline_requests(value, group)}
    seen = {s.name: s.observation.run_id for s in value.stages}
    catalog, flow = requests["catalog.build"], requests["flow.build"]
    assert isinstance(catalog.payload, ProjectBuild) and isinstance(flow.payload, ProjectBuild)
    assert catalog.payload.snapshot == SNAPSHOT and catalog.after == ()
    assert {i.stage: i.id for i in catalog.payload.expected_inputs} == {
        "structure": seen["structure"],
        "processing": seen["processing"],
    }
    # Produced inside the group: pinned later by the parent's result, not guessed here.
    assert [i.stage for i in flow.payload.expected_inputs] == ["flow_evidence"]
    assert flow.after == (requests["architecture.build"].request,)
    assert pipeline_requests(value, group) == pipeline_requests(value, group)

    whole = {r.payload.kind: r for r in pipeline_requests(plan("new"), group)}
    first = whole["snapshot.create"]
    assert first.payload == SnapshotCreate(kind="snapshot.create", expected_latest=SNAPSHOT)
    for kind, request in whole.items():
        if kind != "snapshot.create":
            assert isinstance(request.payload, ProjectBuild)
            assert request.payload.snapshot_from == first.request
            assert first.request in request.after and request.payload.expected_inputs == ()


FORBIDDEN = (
    "approve", "apply", "rollback", "cancel", "budget", "recover", "write", "grant", "send",
    "generate", "generation", "outbound", "trust", "publish", "decision", "permit", "confirm",
    "checkout", "merge", "comment", "review", "skill", "external", "model", "ask",
)  # fmt: skip


def test_the_registry_is_closed_and_holds_no_operator_action() -> None:
    registry = native_registry()
    assert registry.kinds == set(get_args(JobKind))
    for kind in registry.kinds:
        assert not any(word in kind for word in FORBIDDEN), kind
    with pytest.raises(ValueError, match="Duplicate"):
        JobRegistry((SnapshotHandler(), SnapshotHandler()))
    with pytest.raises(ValueError, match="Unknown"):
        JobRegistry((SnapshotHandler(kind="build.apply"),))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "extra",
    ["approval", "approved", "confirmation", "decision", "ticket", "token", "secret", "digest"],
)
def test_payloads_reject_authority_like_fields(extra: str) -> None:
    adapter: TypeAdapter[Any] = TypeAdapter(JobPayload)
    for payload in (
        {"kind": "snapshot.create", "expected_latest": None},
        {"kind": "flow.build", "snapshot": str(SNAPSHOT)},
    ):
        adapter.validate_python(payload)
        with pytest.raises(ValidationError):
            adapter.validate_python({**payload, extra: "yes"})
        with pytest.raises(ValidationError):
            JobRequest.model_validate({"request": str(uuid4()), "payload": payload, extra: "yes"})


def test_requests_are_self_consistent() -> None:
    request, parent = uuid4(), uuid4()
    build = {"kind": "flow.build", "snapshot": str(SNAPSHOT)}
    for body in (
        {"request": request, "payload": build, "after": (request,)},
        {"request": request, "payload": build, "after": (parent, parent)},
        {"request": request, "payload": {"kind": "flow.build"}},
        {"request": request, "payload": {**build, "snapshot_from": parent}, "after": (parent,)},
        {"request": request, "payload": {"kind": "flow.build", "snapshot_from": parent}},
        {"request": request, "payload": {"kind": "build.apply", "snapshot": SNAPSHOT}},
    ):
        with pytest.raises(ValidationError):
            JobRequest.model_validate(body)
    one, two = (JobRequest.model_validate({"request": uuid4(), "payload": build}) for _ in range(2))
    assert one.fingerprint == two.fingerprint
