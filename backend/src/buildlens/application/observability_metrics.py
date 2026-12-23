"""Measured subsets retain their denominators, units and missingness."""

from collections import Counter, defaultdict
from decimal import Decimal
from math import ceil
from statistics import mean
from typing import Any

Data = dict[str, Any]
GENERATORS = {
    "gemini.generate",
    "openai.generate",
    "semantic_local.send",
    "semantic_gemini.send",
    "semantic_openai.send",
}


def summarize(trace: Data) -> Data:
    spans = trace["spans"]
    attempts = {s["id"] for s in spans if s["operation"] in GENERATORS}
    usage = {e["span"]: e["attributes"] for e in trace["events"] if e["kind"] == "usage"}
    counters: Data = {}
    for part in ("input", "output", "reasoning", "cached", "estimated_usd"):
        values = [usage[k][part] for k in attempts if usage.get(k, {}).get(part) is not None]
        if part == "estimated_usd":
            total = str(sum(Decimal(v) for v in values)) if values else None
        else:
            total = sum(values) if values else None
        counters[part] = dict(
            measured=len(values), unknown=len(attempts) - len(values), total=total
        )
    roots = [s for s in spans if not s["parent"]]
    elapsed = roots[0]["duration_ns"] if len(roots) == 1 else None
    return dict(
        duration_ns=elapsed,
        generation_attempts=len(attempts),
        usage=counters,
        incomplete=bool(trace["gaps"]),
        errors=sum(s["status"] == "error" for s in spans),
        qualification="Generation observations only. Cached and reasoning tokens are subsets.",
    )


def recent(traces: list[Data]) -> Data:
    groups: dict[str, list[float]] = defaultdict(list)
    outcomes: Counter[str] = Counter()
    total_cost = Decimal(0)
    known = unknown = incomplete = 0
    for trace in traces:
        row = summarize(trace)
        incomplete += int(row["incomplete"])
        if trace["source"] == "historical":
            outcomes["historical"] += 1
            continue
        if row["duration_ns"] is not None:
            groups["elapsed"].append(row["duration_ns"] / 1e6)
        for s in trace["spans"]:
            if s["duration_ns"] is not None:
                groups[s["operation"]].append(s["duration_ns"] / 1e6)
        outcomes["with_errors" if row["errors"] else "no_recorded_errors"] += 1
        cost = row["usage"]["estimated_usd"]
        known += cost["measured"]
        unknown += cost["unknown"]
        if cost["total"] is not None:
            total_cost += Decimal(cost["total"])
    return dict(
        window=len(traces),
        outcomes=outcomes,
        incomplete=incomplete,
        estimated_usd=str(total_cost) if known else None,
        priced_attempts=known,
        unpriced_attempts=unknown,
        latency_ms={
            name: dict(n=len(xs), mean=mean(xs), p95=sorted(xs)[ceil(0.95 * len(xs)) - 1])
            for name, xs in groups.items()
        },
        qualification="Most recent retained records. Timing is inclusive and can overlap.",
    )


def external_scores(calls: list[Data], feedback: list[Data]) -> Data:
    """Join only exact run IDs, retaining divergent external revisions as conflicts."""
    exported = {c["body"]["id"]: c["body"] for c in calls if c["path"] == "/runs"}
    echoes = {c["body"]["id"] for c in calls if c["path"] == "/feedback"}
    grouped: dict[str, list[Data]] = defaultdict(list)
    for item in feedback:
        if item["run"] in exported and item["id"] not in echoes:
            grouped[item["id"]].append(item)
    metrics: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    conflicts = 0
    for versions in grouped.values():
        if len(versions) != 1:
            conflicts += 1
            continue
        item = versions[0]
        metrics[item["key"]][item["run"]].append(item["score"])
    return dict(
        runs=len(exported),
        conflicting_feedback=conflicts,
        metrics={
            k: dict(
                runs=len(values),
                mean=mean(mean(xs) for xs in values.values()),
                missing=len(exported) - len(values),
            )
            for k, values in metrics.items()
        },
        qualification="External feedback is advisory. Published native scores are excluded.",
    )
