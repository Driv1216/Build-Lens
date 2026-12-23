"""Explicit destinations receive only synthetic identifiers and operational measurements."""

from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid5

from pydantic import Field, StrictBool, model_validator

from buildlens.application.tools import ToolError
from buildlens.domain.experiments import Fingerprint
from buildlens.domain.tools import Contract

Data = dict[str, Any]


class Preview(Contract):
    source: UUID
    purpose: Literal["trace", "experiment", "otlp"]
    workspace_reviewed: StrictBool
    automations_reviewed: StrictBool
    retention_and_cost_reviewed: StrictBool

    @model_validator(mode="after")
    def reviewed(self) -> "Preview":
        if not (
            self.workspace_reviewed
            and self.automations_reviewed
            and self.retention_and_cost_reviewed
        ):
            raise ValueError("All destination checks must be acknowledged")
        return self


class Dispatch(Contract):
    export: UUID
    digest: Fingerprint
    action: Literal["approve", "send", "revoke", "recover", "reconcile", "feedback"]
    cursor: int = Field(default=0, ge=0, le=2048)
    limit: int = Field(default=1, ge=1, le=8)

    @model_validator(mode="after")
    def explicit_send(self) -> "Dispatch":
        if self.action != "send" and self.limit != 1:
            raise ValueError("Batching requires a send command")
        return self


def date(started: str, offset: int) -> datetime:
    return datetime.fromisoformat(started).astimezone(UTC) + timedelta(microseconds=offset // 1000)


def dotted(at: datetime, key: str) -> str:
    return at.strftime("%Y%m%dT%H%M%S%fZ") + key


def native_runs(data: Data, namespace: UUID, project: str) -> list[Data]:
    if data["source"] != "observed" or not data["spans"] or data["gaps"]:
        raise ToolError("TRACE_INCOMPLETE", "denied")
    nodes: dict[str, Data] = {}
    usage = {e["span"]: e["attributes"] for e in data["events"] if e["kind"] == "usage"}
    root = str(uuid5(namespace, data["trace_id"]))
    calls = []
    for s in data["spans"]:
        parent = nodes.get(s["parent"])
        if (s["parent"] and not parent) or (nodes and not parent):
            raise ToolError("TRACE_PARENT_INVALID", "integrity_failed")
        key = str(uuid5(UUID(root), s["id"])) if parent else root
        start = date(data["started"], s["offset_ns"])
        end = date(data["started"], s["offset_ns"] + s["duration_ns"])
        order = (parent["dotted_order"] + "." if parent else "") + dotted(start, key)
        name = s["operation"]
        kind = (
            "llm"
            if s["id"] in usage
            else "tool"
            if name.startswith("tools.")
            else "retriever"
            if name.startswith("retrieval.")
            else "chain"
        )
        metadata = dict(thread_id=root, schema="native.v1", status=s["status"])
        run = dict(
            id=key,
            trace_id=root,
            session_name=project,
            name=name,
            run_type=kind,
            start_time=start.isoformat(),
            end_time=end.isoformat(),
            dotted_order=order,
            inputs={},
            outputs={"execution": s["status"]},
            extra={"metadata": metadata},
        )
        if parent:
            run["parent_run_id"] = parent["id"]
        if s["status"] != "returned":
            run["error"] = s["status"]
        u = usage.get(s["id"])
        if u and u["input"] is not None and u["output"] is not None:
            run["usage_metadata"] = dict(
                input_tokens=u["input"],
                output_tokens=u["output"],
                total_tokens=u["input"] + u["output"],
            )
        nodes[s["id"]] = run
        calls.append(dict(path="/runs", body=run))
    return calls


def otlp(data: Data, namespace: UUID, project: str) -> list[Data]:
    runs = native_runs(data, namespace, project)
    spans = []
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    origin = (date(data["started"], 0) - epoch) // timedelta(microseconds=1) * 1000
    for item, local in zip(runs, data["spans"], strict=True):
        run = item["body"]
        start = origin + local["offset_ns"]
        span = dict(
            traceId=UUID(run["trace_id"]).hex,
            spanId=UUID(run["id"]).hex[-16:],
            name=run["name"],
            kind=1,
            startTimeUnixNano=str(start),
            endTimeUnixNano=str(start + local["duration_ns"]),
            status={"code": 2 if run.get("error") else 0},
            attributes=[],
        )
        if "parent_run_id" in run:
            span["parentSpanId"] = UUID(run["parent_run_id"]).hex[-16:]
        for part in ("input", "output"):
            count = run.get("usage_metadata", {}).get(part + "_tokens")
            if count is not None:
                span["attributes"].append(
                    dict(key="gen_ai.usage." + part + "_tokens", value={"intValue": str(count)})
                )
        spans.append(span)
    resource = dict(attributes=[dict(key="service.name", value={"stringValue": "buildlens"})])
    scopes = [dict(scope={"name": "buildlens.native"}, spans=spans)]
    return [
        dict(
            path="/otel/v1/traces",
            body={"resourceSpans": [dict(resource=resource, scopeSpans=scopes)]},
        )
    ]


def experiment_runs(namespace: UUID, run: Data, trials: list[Data]) -> list[Data]:
    contract = run["contract"]
    reg = contract["registration"]
    dataset = str(uuid5(namespace, contract["dataset_digest"]))
    calls = [dict(path="/datasets", body=dict(id=dataset, name="BL-" + dataset))]
    examples = {}
    for i, name in enumerate(sorted({t["case"] for t in trials})):
        examples[name] = str(uuid5(UUID(dataset), str(i)))
        calls.append(
            dict(
                path="/examples",
                body=dict(
                    id=examples[name],
                    dataset_id=dataset,
                    inputs={"case_index": i},
                    outputs={"criterion": "native_pass"},
                ),
            )
        )
    sessions = {}
    for i, arm in enumerate(reg["arms"]):
        key = str(uuid5(namespace, "arm" + str(i)))
        sessions[arm["name"]] = key
        calls.append(
            dict(
                path="/sessions",
                body=dict(
                    id=key,
                    name="BL-" + key,
                    reference_dataset_id=dataset,
                    num_examples=len(examples),
                    num_repetitions=reg["repeats"],
                    evaluator_keys=["native_pass"],
                    extra={"metadata": {"arm_index": i, "scorer": contract["scorer"]}},
                ),
            )
        )
    for i, t in enumerate(trials):
        key = str(uuid5(namespace, "trial" + str(i)))
        at = datetime.fromisoformat(t["recorded_at"]).astimezone(UTC)
        score = t.get("score", {})
        verdict = score.get("verdict", t["state"])
        body = dict(
            id=key,
            trace_id=key,
            name="offline.score",
            run_type="chain",
            reference_example_id=examples[t["case"]],
            session_id=sessions[t["arm"]],
            session_name="BL-" + sessions[t["arm"]],
            dotted_order=dotted(at, key),
            start_time=at.isoformat(),
            end_time=at.isoformat(),
            inputs={"repeat": t["repeat"]},
            outputs={"verdict": verdict},
            extra={"metadata": {"record": "score_event"}},
        )
        calls.append(dict(path="/runs", body=body))
        values = {
            k: v
            for k, v in score.get("metrics", {}).items()
            if k in {"precision", "recall", "mrr", "ndcg", "ordered_recall"}
        }
        if verdict in {"pass", "fail"}:
            values["native_pass"] = int(verdict == "pass")
        for metric, value in values.items():
            calls.append(
                dict(
                    path="/feedback",
                    body=dict(
                        id=str(uuid5(UUID(key), metric)),
                        run_id=key,
                        trace_id=key,
                        key=metric,
                        score=value,
                        extend_trace_retention=False,
                        feedback_source={"type": "api", "metadata": {"scorer": contract["scorer"]}},
                    ),
                )
            )
    return calls
