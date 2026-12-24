from random import Random
from statistics import mean
from uuid import uuid4

import pytest

from buildlens.application.experiments import matrix, report, resolution
from buildlens.application.paired_inference import (
    CLUSTER_BOUNDED,
    LEGACY_BOOTSTRAP,
    PAIRED_SCORE,
    compare_paired,
    estimator_for,
    paired_score_interval,
    smallest_resolvable_margin,
)
from buildlens.domain.experiments import Arm, Case, Oracle, Register, Revision


def holdout(clusters: int, cases_per_cluster: int = 1) -> Revision:
    return Revision(
        name="paired",
        family="retrieval",
        split="holdout",
        rubric="d" * 64,
        cases=[
            Case(
                name=f"{c}-{i}",
                cluster=f"k{c}",
                stratum="s",
                snapshot=uuid4(),
                query=f"q {c} {i}",
                provenance="a" * 64,
                oracle=Oracle(required=["x"]),
            )
            for c in range(clusters)
            for i in range(cases_per_cluster)
        ],
    )


def one_improvement(clusters: int = 30) -> tuple[Revision, Register, list[dict[str, object]]]:
    dataset = holdout(clusters)
    plan = Register(
        dataset=uuid4(),
        arms=[Arm(name="a", mode="exact"), Arm(name="b", mode="lexical")],
        environment="c" * 64,
    )
    rows = [
        {
            **cell,
            "score": dict(
                verdict="fail" if cell["case"] == "0-0" and cell["arm"] == "a" else "pass",
                forbidden=[],
            ),
        }
        for cell in matrix(dataset, plan)
    ]
    return dataset, plan, rows


def test_ties_and_one_improvement_cannot_exclude_a_two_point_loss() -> None:
    dataset, plan, rows = one_improvement()
    result = report(dataset, plan, rows)
    assert result["estimator"] == PAIRED_SCORE
    assert (result["decision"], result["reason"]) == ("inconclusive", "INSUFFICIENT_RESOLUTION")
    assert result["ci95"][0] < -0.08
    assert result["smallest_resolvable_margin"] > plan.margin
    assert not resolution(dataset, plan)["resolvable"]


def test_an_earlier_report_keeps_its_estimator_and_value() -> None:
    dataset, plan, rows = one_improvement()
    result = report(dataset, plan, rows, LEGACY_BOOTSTRAP)
    assert result["estimator"] == LEGACY_BOOTSTRAP
    assert result["decision"] == "noninferior" and result["ci95"] == [0, pytest.approx(0.1)]
    assert result["smallest_resolvable_margin"] is None


def test_design_selects_the_estimator_and_registration_shows_its_resolution() -> None:
    assert estimator_for([1, 1, 1], 1) == PAIRED_SCORE
    assert estimator_for([1, 2], 1) == estimator_for([1, 1], 3) == CLUSTER_BOUNDED
    # With no discordant pair the chance of seeing none must itself fall to 2.5%.
    for estimator in (PAIRED_SCORE, CLUSTER_BOUNDED):
        for clusters in (30, 128):
            margin = smallest_resolvable_margin(clusters, estimator)
            assert margin is not None and (1 - margin) ** clusters <= 0.0251
            tied = compare_paired([0.0] * clusters, margin=margin + 0.003, estimator=estimator)
            assert tied.decision == "noninferior"
            assert (
                compare_paired([0.0] * clusters, margin=margin - 0.005, estimator=estimator).reason
                == "INSUFFICIENT_RESOLUTION"
            )
    assert smallest_resolvable_margin(128, PAIRED_SCORE) > 0.02  # type: ignore[operator]


def test_score_interval_is_antisymmetric_and_matches_a_hand_checked_case() -> None:
    low, high = paired_score_interval(4, 9, 60)
    assert (-high, -low) == pytest.approx(paired_score_interval(9, 4, 60))
    assert low < -5 / 60 < high
    # No discordant pair reduces to z^2 / (n + z^2).
    z2 = 1.959963984540054**2
    assert paired_score_interval(0, 0, 60) == pytest.approx((-z2 / (60 + z2), z2 / (60 + z2)))


@pytest.mark.parametrize(("clusters", "margin"), [(30, 0.02), (30, 0.1), (60, 0.05), (128, 0.05)])
def test_simulated_false_noninferiority_stays_under_three_percent(
    clusters: int, margin: float
) -> None:
    random = Random(41)
    trials = 3000
    for discordance in (margin, margin + 0.06):
        losses, gains = (discordance + margin) / 2, (discordance - margin) / 2
        accepted = 0
        for _ in range(trials):
            draws = [random.random() for _ in range(clusters)]
            values = [-1.0 if u < losses else 1.0 if u < losses + gains else 0.0 for u in draws]
            accepted += (
                compare_paired(values, margin=margin, estimator=PAIRED_SCORE).decision
                == "noninferior"
            )
        assert accepted / trials <= 0.03


def test_simulated_clustered_design_is_also_conservative() -> None:
    """Rare clusters lose every repeat; the true mean loss sits exactly at the margin."""
    random = Random(43)
    accepted = 0
    for seed in range(300):
        values = [-1.0 if random.random() < 0.1 else 0.0 for _ in range(60)]
        accepted += (
            compare_paired(values, margin=0.1, estimator=CLUSTER_BOUNDED, seed=seed).decision
            == "noninferior"
        )
    assert accepted / 300 <= 0.03


def test_real_effects_are_still_detected() -> None:
    steady = [0.0] * 120 + [1.0] * 6 + [-1.0] * 2
    assert compare_paired(steady, margin=0.05, estimator=PAIRED_SCORE).decision == "noninferior"
    worse = [0.0] * 40 + [-1.0] * 20
    for estimator in (PAIRED_SCORE, CLUSTER_BOUNDED):
        assert compare_paired(worse, margin=0.05, estimator=estimator).decision == "regression"
    partial = [0.25, -0.25] * 40
    result = compare_paired(partial, margin=0.1, estimator=CLUSTER_BOUNDED)
    assert result.decision == "noninferior" and result.delta == mean(partial)


def test_invalid_input_is_refused_and_small_runs_stay_open() -> None:
    with pytest.raises(ValueError):
        compare_paired([0.5] * 30, margin=0.1, estimator=PAIRED_SCORE)
    with pytest.raises(ValueError):
        compare_paired([2.0] * 30, margin=0.1, estimator=CLUSTER_BOUNDED)
    few = compare_paired([1.0] * 29, margin=0.1, estimator=PAIRED_SCORE)
    assert (few.decision, few.reason, few.ci95) == ("inconclusive", "TOO_FEW_CLUSTERS", None)
    assert compare_paired([], margin=0.1, estimator=PAIRED_SCORE).delta is None
