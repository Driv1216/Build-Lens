"""Noninferiority from paired pass rates, valid at the sample sizes this project can afford.

Public interface, shared by every experiment family:

* ``estimator_for(cluster_sizes, repeats)`` names the estimator a design must use. Freeze it in
  the experiment contract before any trial runs.
* ``smallest_resolvable_margin(clusters, estimator)`` is what to show when a design is
  registered: the smallest margin that a run without any observed difference could establish.
* ``compare_paired(cluster_means, ...)`` returns the interval, the decision and its reason.

``cluster_means`` holds one value per independent cluster in [-1, 1]: the mean, over that
cluster's cases and repeats, of candidate success minus baseline success. Order the arms before
looking at results. Both limits are one-sided 97.5% limits.

``paired-score.v1`` applies when each cluster is one case run once, so a value is -1, 0 or 1. The
interval is Tango's score interval (Statistics in Medicine 17, 1998). A decision also needs the
score test's p-value, maximised over the nuisance discordance rate on a grid, to be at most
0.025, because the interval alone reaches a 5% error rate when discordant pairs are rare.

``cluster-bounded-mean.v1`` covers every other design. Its limits are Gaffke's nonparametric
bound for the mean of a bounded variable, which places one extra observation at the worst
possible value, so a run of ties can never look certain. Its coverage is proven for two-valued
outcomes and supported only by simulation for the rest. Limits use seeded Monte Carlo draws.

``cluster-percentile-bootstrap.v0`` is retained only to reproduce reports registered before these
estimators existed. It accepts a true loss equal to the margin about 12% of the time with 30
clusters, so its "noninferior" is not evidence for a new decision.

None of these correct for reusing a holdout, for choosing the best of several candidates, or for
clusters that are not independent.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from functools import lru_cache
from math import exp, inf, lgamma, log, sqrt
from random import Random
from statistics import mean
from typing import Final, Literal

Estimator = Literal["paired-score.v1", "cluster-bounded-mean.v1", "cluster-percentile-bootstrap.v0"]
PAIRED_SCORE: Final = "paired-score.v1"
CLUSTER_BOUNDED: Final = "cluster-bounded-mean.v1"
LEGACY_BOOTSTRAP: Final = "cluster-percentile-bootstrap.v0"

Verdict = Literal["noninferior", "regression", "inconclusive"]
Reason = Literal[
    "LOSS_ABOVE_MARGIN_EXCLUDED",
    "LOSS_ABOVE_MARGIN_ESTABLISHED",
    "TOO_FEW_CLUSTERS",
    "INSUFFICIENT_RESOLUTION",
    "INTERVAL_SPANS_MARGIN",
]

ALPHA: Final = 0.025
_Z: Final = 1.959963984540054
_NUISANCE_STEPS: Final = 40
_DRAWS: Final = 10_000


@dataclass(frozen=True, slots=True)
class PairedComparison:
    estimator: Estimator
    clusters: int
    margin: float
    delta: float | None
    ci95: tuple[float, float] | None
    decision: Verdict
    reason: Reason
    resolvable_margin: float | None
    """Smallest margin that ties alone could establish here; ``None`` for the legacy estimator."""


def estimator_for(cluster_sizes: Collection[int], repeats: int) -> Estimator:
    """The estimator for a design, from its cases per cluster and its repeats per case."""
    return PAIRED_SCORE if repeats == 1 and set(cluster_sizes) <= {1} else CLUSTER_BOUNDED


@lru_cache(maxsize=512)
def smallest_resolvable_margin(clusters: int, estimator: Estimator) -> float | None:
    """Smallest margin, to 0.001, that ``clusters`` tied clusters would establish."""
    if estimator == LEGACY_BOOTSTRAP or clusters < 1:
        return None
    if estimator == CLUSTER_BOUNDED:
        return float(1 - ALPHA ** (1 / clusters))
    low, high = 0, 1000
    while high - low > 1:
        middle = (low + high) // 2
        if _score_establishes(0, 0, clusters, middle / 1000):
            high = middle
        else:
            low = middle
    return high / 1000


def compare_paired(
    cluster_means: Sequence[float],
    *,
    margin: float,
    estimator: Estimator,
    min_clusters: int = 30,
    seed: int = 29,
) -> PairedComparison:
    """Decide whether the candidate may be worse than the baseline by more than ``margin``.

    Pass every cluster: dropping one because a trial failed to finish biases the result, so
    callers must withhold the comparison instead."""
    values = [float(value) for value in cluster_means]
    if any(not -1 <= value <= 1 for value in values) or not 0 <= margin <= 1:
        raise ValueError("Cluster means lie in [-1, 1] and margins in [0, 1]")
    if estimator == PAIRED_SCORE and not set(values) <= {-1.0, 0.0, 1.0}:
        raise ValueError("The paired score estimator needs one trial per cluster and arm")
    n = len(values)
    delta = mean(values) if n else None
    resolvable = smallest_resolvable_margin(n, estimator)
    if n < max(1, min_clusters):
        return PairedComparison(
            estimator, n, margin, delta, None, "inconclusive", "TOO_FEW_CLUSTERS", resolvable
        )
    better = worse = False
    if estimator == PAIRED_SCORE:
        improved, regressed = values.count(1.0), values.count(-1.0)
        interval = paired_score_interval(improved, regressed, n)
        better = interval[0] > -margin and _score_establishes(improved, regressed, n, margin)
        worse = interval[1] < -margin and _score_establishes(regressed, improved, n, -margin)
    elif estimator == CLUSTER_BOUNDED:
        interval = bounded_mean_interval(values, seed)
        better, worse = interval[0] > -margin, interval[1] < -margin
    else:
        interval = _legacy_interval(values, seed)
        better = interval[0] > -margin and len(set(values)) > 1
        worse = interval[1] < -margin
    decision: Verdict = "regression" if worse else "noninferior" if better else "inconclusive"
    reason: Reason = (
        "LOSS_ABOVE_MARGIN_ESTABLISHED"
        if worse
        else "LOSS_ABOVE_MARGIN_EXCLUDED"
        if better
        else "INSUFFICIENT_RESOLUTION"
        if resolvable is not None and resolvable > margin
        else "INTERVAL_SPANS_MARGIN"
    )
    return PairedComparison(estimator, n, margin, delta, interval, decision, reason, resolvable)


def _score(improved: int, regressed: int, n: int, difference: float) -> float:
    """Tango's statistic for H0: P(improved) - P(regressed) = ``difference``."""
    b = -(improved + regressed) + (2 * n - (improved - regressed)) * difference
    c = -regressed * difference * (1 - difference)
    rate = (sqrt(max(b * b - 8 * n * c, 0.0)) - b) / (4 * n)
    variance = n * (2 * rate + difference * (1 - difference))
    excess = improved - regressed - n * difference
    if variance < 1e-12:
        return inf if excess > 1e-9 else -inf if excess < -1e-9 else 0.0
    return excess / sqrt(variance)


def paired_score_interval(improved: int, regressed: int, n: int) -> tuple[float, float]:
    """95% score interval for the difference of two paired proportions."""

    def lower(up: int, down: int) -> float:
        low, high = -1 + 1e-9, (up - down) / n
        if high <= low:
            return -1.0
        for _ in range(48):
            middle = (low + high) / 2
            if _score(up, down, n, middle) > _Z:
                low = middle
            else:
                high = middle
        return low

    return lower(improved, regressed), -lower(regressed, improved)


@lru_cache(maxsize=1024)
def _score_establishes(improved: int, regressed: int, n: int, margin: float) -> bool:
    """Whether H0 "the loss is ``margin`` or more" is rejected for every nuisance value."""
    observed = _score(improved, regressed, n, -margin)
    if observed <= _Z:
        return False
    region = [
        (up, down, lgamma(n + 1) - lgamma(up + 1) - lgamma(down + 1) - lgamma(n - up - down + 1))
        for up in range(n + 1)
        for down in range(n + 1 - up)
        if _score(up, down, n, -margin) >= observed - 1e-9
    ]
    floor, span = max(0.0, -margin), (1 - abs(margin)) / 2
    for step in range(_NUISANCE_STEPS + 1):
        up_rate = floor + span * (step / _NUISANCE_STEPS) ** 2
        rates = (up_rate, up_rate + margin, 1 - 2 * up_rate - margin)
        logs = [log(rate) if rate > 1e-12 else -inf for rate in rates]
        total = 0.0
        for up, down, ways in region:
            for count, value in zip((up, down, n - up - down), logs, strict=True):
                if count:
                    ways += count * value
            total += exp(ways)
        if total > ALPHA:
            return False
    return True


def bounded_mean_interval(values: Sequence[float], seed: int) -> tuple[float, float]:
    """Gaffke limits for the mean of a variable in [-1, 1], from independent observations."""
    groups = Counter(values)
    support = sorted(groups)
    random = Random(seed)
    lower, upper = [], []
    for _ in range(_DRAWS):
        weights = [random.gammavariate(groups[value], 1.0) for value in support]
        extra = random.gammavariate(1.0, 1.0)
        total = sum(weights) + extra
        inner = sum(w * value for w, value in zip(weights, support, strict=True))
        lower.append((inner - extra) / total)
        upper.append((inner + extra) / total)
    rank = int(ALPHA * _DRAWS) - 1
    return sorted(lower)[rank], sorted(upper)[-rank - 1]


def _legacy_interval(values: Sequence[float], seed: int) -> tuple[float, float]:
    random = Random(seed)
    n = len(values)
    samples = sorted(mean(random.choices(values, k=n)) for _ in range(2000))
    return samples[49], samples[1949]
