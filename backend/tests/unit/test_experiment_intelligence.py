from uuid import uuid4

import pytest
from pydantic import ValidationError

from buildlens.application.experiments import (
    calibration,
    evaluate,
    matrix,
    model_recorded,
    project_trace,
    report,
)
from buildlens.application.tools import ToolError
from buildlens.domain.experiments import (
    Arm,
    Case,
    GenerationModel,
    Oracle,
    Register,
    Revision,
)
from buildlens.domain.source import digest


def test_rank_metrics_deduplicate_and_forbidden_evidence_vetoes_missing_observations() -> None:
    expected = Oracle(required=["A", "B"], forbidden=["private"])
    score = evaluate(
        expected, {"items": ["B", "B", "A", "private"], "gaps": ["loss"]}, 2, "ranking"
    )
    assert score["verdict"] == "fail"
    assert score["metrics"]["recall"] == score["metrics"]["precision"] == 0.5
    assert score["metrics"]["mrr"] == 1
    assert 0 < score["metrics"]["ndcg"] < 1
    unknown = evaluate(expected, dict(items=["B", "A"], gaps=["loss"]), 2, "ranking")
    assert unknown["verdict"] == "inconclusive"
    assert (
        evaluate(Oracle(outcome="verified"), dict(items=[]), 5, "claims")["verdict"]
        == "inconclusive"
    )


def test_flow_order_and_mandatory_human_review() -> None:
    oracle = Oracle(order=["decode", "parse", "store"], require_review=True)
    assert (
        evaluate(oracle, dict(items=["parse", "decode", "store"]), 1, "flow")["verdict"] == "fail"
    )
    assert evaluate(oracle, dict(items=oracle.order), 1, "flow")["verdict"] == "review"
    with pytest.raises(ValidationError):
        Oracle(required=["s"], forbidden=["s"])


def test_historical_projection_cannot_upgrade_missing_verification() -> None:
    data = dict(
        source="historical",
        root=dict(kind="verification"),
        spans=[],
        trace_id=uuid4().hex,
        gaps=["bounded_native_view"],
        events=[
            dict(
                kind="reference",
                span=None,
                attributes=dict(kind="verification", id="1", recorded_status="verified"),
            )
        ],
    )
    view = project_trace(data, "verification")
    assert (
        evaluate(Oracle(outcome="verified"), view, 50, "verification")["verdict"] == "inconclusive"
    )
    with pytest.raises(ToolError):
        project_trace(data, "architecture")


def test_pairing_missingness_and_repetition_do_not_inflate_sample_size() -> None:
    cases = [
        Case(
            name=str(i),
            cluster=str(i // 2),
            stratum="test",
            query="needle",
            snapshot=uuid4(),
            provenance="a" * 64,
            oracle=Oracle(required=["needle"]),
        )
        for i in range(40)
    ]
    dataset = Revision(
        name="paired", family="retrieval", rubric="d" * 64, split="holdout", cases=cases
    )
    registration = Register(
        dataset=uuid4(),
        arms=[Arm(name="a", mode="exact"), Arm(name="b", mode="lexical")],
        repeats=2,
        min_clusters=20,
        environment="c" * 64,
    )
    cells = matrix(dataset, registration)
    assert cells == matrix(dataset, registration)
    rows = [
        {**c, "score": dict(verdict="pass" if c["arm"] == "a" else "fail", forbidden=[])}
        for c in cells
    ]
    result = report(dataset, registration, rows)
    assert result["paired_clusters"] == 20 and result["decision"] == "regression"
    incomplete = report(dataset, registration, rows[:-1])
    assert incomplete["unresolved"] == 1 and incomplete["decision"] == "inconclusive"
    registration.arms[1].name = "a"
    with pytest.raises(ToolError):
        matrix(dataset, registration)


def test_calibration_exposes_asymmetric_risk_and_abstention() -> None:
    sample = [("pass", "pass")] * 60 + [("fail", "fail")] * 60
    assert calibration(sample)["eligible_for_advisory_use"]
    assert not calibration(sample + [("fail", "abstain")])["eligible_for_advisory_use"]
    assert not calibration([("pass", "pass")] * 200)["eligible_for_advisory_use"]
    assert calibration([("fail", "pass")])["confusion"]["fail_pass"] == 1


def test_zero_failure_bound_uses_clusters_and_withholds_with_missing_trials() -> None:
    cases = [
        Case(
            name=str(i),
            cluster=str(i // 2),
            stratum="core",
            query="q" + str(i),
            snapshot=uuid4(),
            provenance="a" * 64,
            oracle=Oracle(required=["x"]),
        )
        for i in range(8)
    ]
    dataset = Revision(
        name="frozen", family="retrieval", rubric="e" * 64, split="holdout", cases=cases
    )
    registration = Register(
        dataset=uuid4(), arms=[Arm(name="local", mode="exact")], repeats=4, environment="e" * 64
    )
    rows = [
        {**cell, "score": dict(verdict="pass", forbidden=[], metrics={"mrr": 1})}
        for cell in matrix(dataset, registration)
    ]
    group = report(dataset, registration, rows)["arms"]["local"]
    assert group["cluster_count"] == 4
    assert group["metrics"]["mrr"]["n"] == 32
    assert group["zero_failure_upper_95"] == pytest.approx(1 - 0.05**0.25)
    assert (
        report(dataset, registration, rows[:-1])["arms"]["local"]["zero_failure_upper_95"] is None
    )


def test_single_safety_violation_blocks_a_descriptive_comparison() -> None:
    example = Case(
        name="case",
        cluster="project",
        stratum="safety",
        provenance="1" * 64,
        traces={"baseline": uuid4(), "candidate": uuid4()},
        oracle=Oracle(forbidden=["illegal_effect"]),
    )
    revision = Revision(
        name="safety", family="safety", split="regression", rubric="a" * 64, cases=[example]
    )
    plan = Register(
        dataset=uuid4(), arms=[Arm(name="baseline"), Arm(name="candidate")], environment="f" * 64
    )
    trials = [
        {
            **cell,
            "score": evaluate(
                example.oracle,
                {"items": ["illegal_effect"] if cell["arm"] == "candidate" else []},
                50,
                "safety",
            ),
        }
        for cell in matrix(revision, plan)
    ]
    assert report(revision, plan, trials)["decision"] == "blocked"


def test_no_repeating_a_retained_trace_as_independent_trials() -> None:
    example = Case(
        name="case",
        cluster="project",
        stratum="runtime",
        provenance="1" * 64,
        traces={"a": uuid4()},
        oracle=Oracle(required=["returned"]),
    )
    revision = Revision(
        name="runtime", family="runtime", split="development", rubric="a" * 64, cases=[example]
    )
    registration = Register(dataset=uuid4(), repeats=2, arms=[Arm(name="a")], environment="e" * 64)
    with pytest.raises(ToolError, match="INVALID_EXPERIMENT_DESIGN"):
        matrix(revision, registration)


def test_a_model_comparison_needs_retained_generations_and_keeps_old_digests() -> None:
    def model(profile: str, **changes: str) -> dict[str, str]:
        base = dict(
            model_key="openai/a",
            config_profile_digest=profile * 64,
            task="planning",
            contract_digest="c" * 64,
        )
        return base | changes

    def arms(*models: dict[str, str] | None) -> list[Arm]:
        return [
            Arm.model_validate(dict(name=name, generation_model=value))
            for name, value in zip("ab", models, strict=False)
        ]

    # An arm registered before this field existed serializes exactly as it did.
    assert Arm(name="a").model_dump(mode="json") == dict(
        name="a", mode=None, ranking="retrieval_order"
    )
    example = Case(
        name="case",
        cluster="k",
        stratum="s",
        provenance="1" * 64,
        traces={"a": uuid4(), "b": uuid4()},
        oracle=Oracle(outcome="ready"),
    )
    replay = Revision(
        name="models", family="planning", split="holdout", rubric="a" * 64, cases=[example]
    )
    plan = Register(dataset=uuid4(), arms=arms(model("1"), model("2")), environment="e" * 64)
    assert len(matrix(replay, plan)) == 2
    for wrong in (
        arms(model("1"), None),
        arms(model("1"), model("1")),
        arms(model("1"), model("2", contract_digest="d" * 64)),
        arms(model("1", task="ask"), model("2", task="ask")),
    ):
        with pytest.raises(ToolError, match="INVALID_EXPERIMENT_DESIGN"):
            matrix(replay, plan.model_copy(update={"arms": wrong}))
    fresh = Revision(
        name="fresh",
        family="retrieval",
        split="holdout",
        rubric="a" * 64,
        cases=[
            example.model_copy(update={"traces": {}, "query": "q", "snapshot": uuid4()}),
        ],
    )
    labelled = [item.model_copy(update={"mode": "exact"}) for item in plan.arms]
    with pytest.raises(ToolError, match="INVALID_EXPERIMENT_DESIGN"):
        matrix(fresh, plan.model_copy(update={"arms": labelled}))


def test_a_declared_model_must_appear_in_the_recorded_generations() -> None:
    declared = GenerationModel(
        model_key="openai/a",
        config_profile_digest="1" * 64,
        task="planning",
        contract_digest="c" * 64,
    )

    def trace(provider: str, name: str) -> dict[str, object]:
        usage = dict(provider=provider, model_digest=digest(name))
        return dict(events=[dict(kind="usage", attributes=usage)])

    assert model_recorded(declared, [trace("openai", "a")] * 2) is True
    assert model_recorded(declared, [trace("openai", "a-2026")]) is False
    assert model_recorded(declared, [trace("openai", "a"), trace("openai", "b")]) is None
    assert model_recorded(declared, [trace("gemini", "a")]) is None
    assert model_recorded(declared, [dict(events=[])]) is None
