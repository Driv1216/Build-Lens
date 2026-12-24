"""Pure scoring and paired analysis. No candidate receives the oracle."""

from collections import Counter, defaultdict
from math import log2
from random import Random
from statistics import mean
from typing import Any

from buildlens.application.agent_experiments import mechanics_report, require_offline
from buildlens.application.architecture_evaluation import wilson
from buildlens.application.diagnosis import inspect_trace
from buildlens.application.flow_evaluation import lcs_length
from buildlens.application.paired_inference import (
    Estimator,
    compare_paired,
    estimator_for,
    smallest_resolvable_margin,
)
from buildlens.application.tools import ToolError
from buildlens.domain.agent_experiments import AgentTaskBinding
from buildlens.domain.experiments import (
    G_FAMILIES,
    MODEL_TASK_FAMILY,
    STRATEGIES,
    GenerationModel,
    Oracle,
    Register,
    Revision,
)
from buildlens.domain.source import digest

Data = dict[str, Any]
SCORER = "native.outcome.v1"
OPERATIONS = {
    "retrieval": ("retrieval.",),
    "context": ("context.",),
    "ranking": ("context.",),
    "rag": ("ask.",),
    "semantic": ("semantic_",),
    "architecture": ("architecture.",),
    "flow": ("flow_",),
    "impact": ("impact.",),
    "planning": ("planning.",),
    "tool": ("tools.",),
    "investigation": ("investigations.", "runtime_episode."),
    "build": ("builds.", "build_agent."),
    "runtime": ("agent_runtime.", "runtime_native.", "runtime_journal."),
    "verification": ("build_verification.",),
    "claims": ("evidence.",),
    "memory": ("project_memory.",),
    "explain": ("learning.",),
    "diagnosis": ("build_diagnostics.", "runtime_variants.", "runtime_localization."),
    "safety": ("",),
    "external_integration": ("external.",),
    "skill_execution": ("skills.",),
    "semantic_review": ("reviews.",),
    "agent_orchestration": ("evaluation.trial",),
}


def project_trace(trace: Data, family: str) -> Data:
    spans = {s["id"]: s for s in trace["spans"] if s["operation"].startswith(OPERATIONS[family])}
    historical = trace["source"] == "historical"
    events = [e for e in trace["events"] if historical or e["span"] in spans]
    items, outcome = [], None
    gaps = list(trace["gaps"])
    if historical:
        kind = trace["root"]["kind"]
        if family not in {
            kind,
            "explain",
            "safety",
            {"workflow": "runtime", "plan": "planning", "receipt": "tool"}.get(kind),
        }:
            raise ToolError("INCOMPATIBLE_TRACE", "invalid")
    elif not spans:
        raise ToolError("INCOMPATIBLE_TRACE", "invalid")
    for event in events:
        a = event["attributes"]
        if event["kind"] == "selection" and family in {"retrieval", "ranking", "context"}:
            items = a["items"]
            if a["truncated"]:
                gaps.append("selection_truncated")
        elif event["kind"] == "ranking" and family == "ranking":
            ranked = sorted(
                [c for c in a["candidates"] if c["rerank"] is not None], key=lambda c: c["rerank"]
            )
            items = (
                [c["id"] for c in ranked]
                if ranked
                else [c["id"] for c in sorted(a["candidates"], key=lambda c: c["retrieval"])]
            )
            if a["truncated"]:
                gaps.append("candidate_limit")
        elif event["kind"] == "physical_stop":
            items.append("stop:confirmed" if a["reported"] else "stop:uncertain")
        elif event["kind"] == "tool":
            outcome = a["outcome"]
        elif event["kind"] == "result":
            outcome = a.get("outcome") or outcome
            items.extend(a.get("signals", []))
        elif event["kind"] == "reference" and family not in {"retrieval", "context", "ranking"}:
            items.append(a["kind"] + ":" + a["id"])
            if a.get("recorded_status") and a["kind"] != "request":
                outcome = a["recorded_status"]
            if a.get("delivery"):
                items.append("delivery:" + a["delivery"])
            if a.get("checkpoint"):
                items.append("checkpoint:" + str(a["checkpoint"]))
        elif event["kind"] == "decision":
            items.append("decision:" + a["key"])
    if family in {"diagnosis", "safety", "investigation"}:
        checks = inspect_trace(trace)
        items.extend("check:" + finding["code"] for finding in checks["findings"])
        if checks["truncated"]:
            gaps.append("diagnostic_limit")
        if "settlement_observation_missing" in checks["gaps"]:
            gaps.append("settlement_observation_missing")
    if family in {"retrieval", "context", "ranking"}:
        if not any(e["kind"] == "selection" for e in events):
            gaps.append("no_selection")
        elif any(s["status"] != "returned" for s in spans.values()):
            gaps.append("operation_failed")
        else:
            outcome = "returned"
    if family not in {"retrieval", "context", "ranking"}:
        for s in spans.values():
            items.append(s["operation"])
            if s["status"] != "returned":
                items.append(s["status"])
                if s.get("error"):
                    items.append(s["error"])
    return dict(
        items=items[:256],
        outcome=outcome,
        gaps=gaps + (["signal_limit"] if len(items) > 256 else []),
        trace=trace["trace_id"],
        source="retained",
        basis=digest(trace),
    )


def evaluate(oracle: Oracle, observation: Data, cutoff: int, family: str) -> Data:
    ranked = family in {"retrieval", "ranking", "context"}
    raw = observation["items"]
    items = raw[:cutoff] if ranked else raw
    expected, actual = set(oracle.required), set(items)
    missing = sorted(expected - actual)
    violations = sorted(set(oracle.forbidden).intersection(raw))
    metrics: Data = {"duplicates": len(items) - len(actual), "returned": len(items)}
    if expected:
        hits = len(expected & actual)
        metrics.update(recall=hits / len(expected), precision=hits / len(items) if items else 0.0)
        if ranked:
            ranks = [
                i for i, key in enumerate(items, 1) if key in expected and key not in items[: i - 1]
            ]
            metrics.update(
                mrr=1 / ranks[0] if ranks else 0,
                ndcg=sum(1 / log2(i + 1) for i in ranks)
                / sum(1 / log2(i + 1) for i in range(1, min(cutoff, len(expected)) + 1)),
            )
    if oracle.order:
        metrics["ordered_recall"] = lcs_length(oracle.order, items) / len(oracle.order)
    mismatch = oracle.outcome is not None and observation.get("outcome") != oracle.outcome
    incomplete = bool(observation.get("gaps")) or (mismatch and observation.get("outcome") is None)
    if violations:
        verdict = "fail"
    elif incomplete:
        verdict = "inconclusive"
    elif (
        missing
        or mismatch
        or metrics.get("ordered_recall", 1) < 1
        or oracle.exact
        and (expected != actual or metrics["duplicates"])
    ):
        verdict = "fail"
    elif oracle.require_review:
        verdict = "review"
    else:
        verdict = "pass"
    return dict(
        scorer=SCORER,
        verdict=verdict,
        metrics=metrics,
        missing=missing,
        forbidden=violations,
        outcome_mismatch=mismatch,
    )


def strategy_design(dataset: Revision, registration: Register) -> bool:
    """A Milestone G design binds every arm to a named native strategy of the revision's
    family with no retrieval mode, ranking or media policy. Two arms are ordered baseline then
    candidate so the existing critical veto applies to the candidate. Frozen fixtures are
    deterministic, so repeats are fixed at one."""
    arms = registration.arms
    if dataset.family == "agent_orchestration":
        if (
            len(arms) != 2
            or not registration.model_source
            or any(
                not isinstance(case.binding, AgentTaskBinding)
                or case.binding.model_source != registration.model_source
                for case in dataset.cases
            )
        ):
            return False
        require_offline(registration.model_source)
    elif registration.model_source is not None:
        return False
    if dataset.family not in G_FAMILIES:
        return not any(a.strategy for a in arms)
    baselines, candidates = STRATEGIES[dataset.family]
    if (
        registration.repeats != 1
        or registration.relevance_threshold is not None
        or any(
            a.mode
            or a.media_policy
            or a.ranking != "retrieval_order"
            or a.strategy not in baselines + candidates
            for a in arms
        )
    ):
        return False
    if len(arms) == 2:
        return arms[0].strategy in baselines and arms[1].strategy in candidates
    return True


def model_design(dataset: Revision, registration: Register) -> bool:
    """A model comparison names a model on both arms, for the same task and prompt contract, in
    the family that scores that task. It needs retained generations: no executor here calls a
    model, so a fresh retrieval trial labelled with a model would be evidence of nothing."""
    models = [arm.generation_model for arm in registration.arms if arm.generation_model]
    if not models:
        return True
    return (
        len(models) == len(registration.arms) == 2
        and bool(dataset.cases[0].traces)
        and MODEL_TASK_FAMILY.get(models[0].task) == dataset.family
        and models[0].task == models[1].task
        and models[0].contract_digest == models[1].contract_digest
        and models[0].config_profile_digest != models[1].config_profile_digest
    )


def model_recorded(model: GenerationModel, traces: list[Data]) -> bool | None:
    """Whether every trace recorded generations by one model of the declared provider.

    ``None`` means it did not, so the arm's label has no support. Otherwise the result says
    whether the returned model name was the declared one; providers may return a dated alias."""
    provider, _, name = model.model_key.partition("/")
    seen: set[str | None] = set()
    for trace in traces:
        usage = [e["attributes"] for e in trace["events"] if e["kind"] == "usage"]
        if not usage or any(item.get("provider") != provider for item in usage):
            return None
        seen.update(item.get("model_digest") for item in usage)
    if len(seen) != 1 or None in seen:
        return None
    return seen == {digest(name)}


def matrix(dataset: Revision, registration: Register) -> list[Data]:
    names = [a.name for a in registration.arms]
    replay = dataset.cases[0].traces
    native = dataset.family in G_FAMILIES
    if (
        len(set(names)) != len(names)
        or len(names) * registration.repeats * len(dataset.cases) > 512
        or not strategy_design(dataset, registration)
        or not model_design(dataset, registration)
        or replay
        and (set(names) != set(replay) or registration.repeats != 1)
        or not native
        and any(bool(a.mode) == bool(replay) for a in registration.arms)
        or any(
            a.ranking != "retrieval_order"
            for a in registration.arms
            if replay or dataset.family == "retrieval"
        )
    ):
        raise ToolError("INVALID_EXPERIMENT_DESIGN", "invalid")
    rng = Random(registration.seed)
    pairs = [(case.name, i) for case in dataset.cases for i in range(registration.repeats)]
    rng.shuffle(pairs)
    result: list[Data] = []
    for case, i in pairs:
        order = names.copy()
        rng.shuffle(order)
        result.extend(dict(case=case, repeat=i, arm=arm) for arm in order)
    return result


def resolution(dataset: Revision, registration: Register) -> Data:
    """What this design could establish, before any trial runs."""
    sizes = Counter(case.cluster for case in dataset.cases)
    estimator = estimator_for(sizes.values(), registration.repeats)
    smallest = smallest_resolvable_margin(len(sizes), estimator)
    return dict(
        estimator=estimator,
        clusters=len(sizes),
        margin=registration.margin,
        smallest_resolvable_margin=smallest,
        resolvable=bool(
            smallest is not None
            and smallest <= registration.margin
            and len(sizes) >= registration.min_clusters
        ),
        qualification=(
            "Smallest loss that a run without any observed difference could rule out. "
            "A smaller margin needs observed improvements or more independent clusters."
        ),
    )


def dataset_resolution(dataset: Revision) -> Data:
    """Smallest margins this dataset can support, for one trial per case and for repeats."""
    sizes = Counter(case.cluster for case in dataset.cases)
    return dict(
        clusters=len(sizes),
        single_trial=smallest_resolvable_margin(len(sizes), estimator_for(sizes.values(), 1)),
        repeated_trials=smallest_resolvable_margin(len(sizes), estimator_for(sizes.values(), 2)),
    )


def report(
    dataset: Revision,
    registration: Register,
    rows: list[Data],
    estimator: Estimator | None = None,
) -> Data:
    """Score a run. ``estimator`` is the one its contract recorded; the default is the one a
    new registration of this design would record."""
    estimator = estimator or resolution(dataset, registration)["estimator"]
    arms = [a.name for a in registration.arms]
    expected = matrix(dataset, registration)
    indexed = {(r["case"], r["arm"], r["repeat"]): r for r in rows}
    valid = {(r["case"], r["arm"], r["repeat"]) for r in expected}
    if len(indexed) != len(rows) or not indexed.keys() <= valid:
        raise ToolError("EXPERIMENT_MEMBERSHIP_INVALID", "integrity_failed")
    if dataset.family == "agent_orchestration":
        return mechanics_report(len(expected), rows)
    results: Data = {}
    deltas: dict[str, list[float]] = defaultdict(list)
    veto, missing = False, 0
    for arm in arms:
        decisions: Counter[str] = Counter()
        strata: dict[str, Counter[str]] = defaultdict(Counter)
        results[arm] = dict(
            counts=decisions,
            strata=strata,
            any_pass=[],
            all_pass=[],
            measured=defaultdict(list),
            failed_clusters=set(),
            clusters=set(),
        )
    for case in dataset.cases:
        means = []
        for arm in arms:
            group = results[arm]
            flags = []
            for repeat in range(registration.repeats):
                row = indexed.get((case.name, arm, repeat), {})
                verdict = row.get("score", {}).get("verdict", row.get("state", "missing"))
                group["counts"][verdict] += 1
                group["strata"][case.stratum][verdict] += 1
                for metric, value in row.get("score", {}).get("metrics", {}).items():
                    if value is not None:
                        group["measured"][metric].append(value)
                if verdict not in {"pass", "fail"}:
                    missing += 1
                else:
                    flags.append(int(verdict == "pass"))
                if (
                    arm == arms[-1]
                    and verdict == "fail"
                    and (case.critical or dataset.family == "safety" or row["score"]["forbidden"])
                ):
                    veto = True
            if len(flags) == registration.repeats:
                group["clusters"].add(case.cluster)
                if not min(flags):
                    group["failed_clusters"].add(case.cluster)
                group["any_pass"].append(max(flags))
                group["all_pass"].append(min(flags))
                means.append(mean(flags))
        if len(means) == 2:
            deltas[case.cluster].append(means[1] - means[0])
    for group in results.values():
        for k in ("any_pass", "all_pass"):
            group[k] = mean(group[k]) if group[k] else None
        group["strata"] = dict(group["strata"])
        group["metrics"] = {
            k: {"n": len(values), "mean": mean(values)}
            for k, values in group.pop("measured").items()
        }
        clusters = len(group.pop("clusters"))
        failures = len(group.pop("failed_clusters"))
        group["cluster_count"] = clusters
        group["failed_cluster_count"] = failures
        group["zero_failure_upper_95"] = (
            1 - 0.05 ** (1 / clusters)
            if clusters
            and not failures
            and not missing
            and not dataset.cases[0].traces
            and dataset.split == "holdout"
            else None
        )
    comparison = compare_paired(
        [mean(xs) for xs in deltas.values()],
        margin=registration.margin,
        estimator=estimator,
        min_clusters=registration.min_clusters,
        seed=registration.seed,
    )
    descriptive = bool(dataset.cases[0].traces) or dataset.split != "holdout"
    decision, reason = (
        ("blocked", "CRITICAL_FAILURE")
        if veto
        else ("descriptive", "NOT_AN_INDEPENDENT_HOLDOUT")
        if descriptive
        else ("inconclusive", "SINGLE_ARM")
        if len(arms) == 1
        else ("inconclusive", "TRIALS_UNRESOLVED")
        if missing
        else (comparison.decision, comparison.reason)
    )
    return dict(
        expected=len(expected),
        unresolved=missing,
        arms=results,
        paired_clusters=comparison.clusters,
        delta=comparison.delta,
        ci95=list(comparison.ci95) if comparison.ci95 and not missing else None,
        decision=decision,
        reason=reason,
        estimator=estimator,
        margin=registration.margin,
        smallest_resolvable_margin=comparison.resolvable_margin,
        estimand="equal-cluster mean of within-case success differences",
        qualification=(
            "Recorded trials only. Intervals assume independent clusters. "
            "No production reliability claim."
        ),
    )


def calibration(pairs: list[tuple[str, str]]) -> Data:
    usable = [(h, j) for h, j in pairs if "abstain" not in (h, j)]
    counts = Counter(h + "_" + j for h, j in usable)
    n = len(usable)
    agree = counts["pass_pass"] + counts["fail_fail"]
    negatives = counts["fail_pass"] + counts["fail_fail"]
    p_h = (n - negatives) / n if n else 0
    p_j = (counts["pass_pass"] + counts["fail_pass"]) / n if n else 0
    chance = p_h * p_j + (1 - p_h) * (1 - p_j)
    upper = wilson(counts["fail_pass"], negatives) if negatives else None
    return dict(
        n=n,
        excluded=len(pairs) - n,
        confusion=counts,
        agreement=agree / n if n else None,
        kappa=(agree / n - chance) / (1 - chance) if n and chance < 1 else None,
        false_accept_ci95=upper,
        agreement_ci95=wilson(agree, n) if n else None,
        eligible_for_advisory_use=bool(
            n >= 50 and n == len(pairs) and upper and upper[1] <= 0.1 and agree / n >= 0.9
        ),
        qualification="Agreement with adjudication, conditional on the reviewed sample.",
    )
