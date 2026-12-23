"""Reference-free consistency checks over recorded facts. No action or replay permissions."""

from collections import defaultdict
from typing import Any

Data = dict[str, Any]


def inspect_trace(trace: Data) -> Data:
    events: dict[str, list[tuple[int, Data]]] = defaultdict(list)
    findings, gaps = [], list(trace["gaps"])
    for index, event in enumerate(trace["events"]):
        if event["span"]:
            events[event["span"]].append((index, event))

    def record(code: str, node: Data, indices: list[int], kind: str) -> None:
        findings.append(
            dict(
                code=code,
                span=node["id"],
                events=indices,
                classification=kind,
                attribution="unresolved",
            )
        )

    for node in trace["spans"]:
        entries = events[node["id"]]
        results = [(i, e["attributes"]) for i, e in entries if e["kind"] == "result"]
        if node["status"] in {"error", "interrupted"}:
            record("execution_" + node["status"], node, [], "observation")
        if node["operation"] == "investigations.settle_runtime":
            stops = [
                (i, e["attributes"]["reported"]) for i, e in entries if e["kind"] == "physical_stop"
            ]
            if len(stops) != 1 or len(results) != 1:
                gaps.append("settlement_observation_missing")
                continue
            i, confirmed = stops[0]
            j, result = results[0]
            # A replay of an already-settled operation can return an unchanged state.
            # Only a recorded transition can demonstrate a premature release.
            transitions = [
                (k, e["attributes"]) for k, e in entries if e["kind"] == "reservation_transition"
            ]
            if not confirmed and result["outcome"] == "released":
                if len(transitions) == 1 and transitions[0][1]["released"]:
                    record("premature_release", node, [i, j, transitions[0][0]], "violation")
                else:
                    record("release_requires_journal_review", node, [i, j], "observation")
            elif not confirmed and result["outcome"] == "reserved":
                record("reservation_held", node, [i, j], "observation")
        if node["operation"].startswith("runtime_localization."):
            for i, result in results:
                if result["outcome"] == "observed_divergence":
                    record("observed_divergence", node, [i], "observation")
                if "corroboration_required" in result["signals"]:
                    gaps.append("uninstrumented_corroboration_required")
        if node["operation"] == "runtime_variants.run":
            for i, result in results:
                if result["outcome"] == "same_failure_reproduced":
                    record("same_failure_reproduced", node, [i], "observation")
        for i, e in entries:
            a = e["attributes"]
            if e["kind"] == "selection" and len(set(a["items"])) != len(a["items"]):
                record("duplicate_evidence", node, [i], "violation")
            if e["kind"] == "tool" and a["outcome"] in {"denied", "timeout", "failed"}:
                record("tool_" + a["outcome"], node, [i], "observation")
            if e["kind"] == "usage":
                for component, total in (("cached", "input"), ("reasoning", "output")):
                    if (
                        a.get(component) is not None
                        and a.get(total) is not None
                        and a[component] > a[total]
                    ):
                        record("usage_inconsistent", node, [i], "violation")
    return dict(
        findings=findings[:128],
        gaps=sorted(set(gaps)),
        truncated=len(findings) > 128,
        attribution="unresolved",
        qualification="These checks cover recorded facts only. Missing evidence can hide failures.",
    )
