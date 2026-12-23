"""Keep measured mismatches, interpretations and interventions independently addressable."""

from typing import Any
from uuid import UUID, uuid5

from buildlens.application.diagnosis import inspect_trace
from buildlens.application.experiments import OPERATIONS, evaluate, project_trace
from buildlens.application.tools import ToolError
from buildlens.domain.experiments import Case, Finding, Incident, Promote, Revision
from buildlens.domain.source import digest
from buildlens.infrastructure.evaluation.platform import Platform
from buildlens.infrastructure.persistence import observability_schema as db


class Failures(Platform):
    def open(self, case: Incident) -> UUID:
        trace = self.get(db.TRACES, case.trace).payload
        if case.span:
            anchor = next((s for s in trace["spans"] if s["id"] == case.span), None)
        else:
            anchor = next((e for i, e in enumerate(trace["events"]) if i == case.event), None)
        if anchor is None:
            raise ToolError("ANCHOR_NOT_FOUND")
        span = anchor["id"] if case.span else anchor.get("span")
        if span and not any(
            s["id"] == span and s["operation"].startswith(OPERATIONS[case.family])
            for s in trace["spans"]
        ):
            raise ToolError("INCIDENT_SCOPE_MISMATCH", "invalid")
        observed = project_trace(trace, case.family)
        score = evaluate(case.expected, observed, 50, case.family)
        data = dict(
            incident=case.model_dump(mode="json"),
            anchor_digest=digest(anchor),
            observation=observed,
            checks=inspect_trace(trace),
            score=score,
            attribution="unresolved",
        )
        key = uuid5(self.project, digest(data))
        self.pin(case.trace, "incident/" + str(key))
        return self.put(db.INCIDENTS, data, key, trace=case.trace)

    def assess_finding(self, item: Finding) -> UUID:
        incident = self.get(db.INCIDENTS, item.incident)
        case = Incident.model_validate(incident.payload["incident"])
        traces = {key: self.get(db.TRACES, key).payload for key in item.evidence}
        if case.trace not in traces:
            raise ToolError("MISSING_INCIDENT_TRACE", "invalid")
        conclusion = "suspected"
        evidence: list[dict[str, Any]] = []
        ids = [item.control, item.treatment, item.restoration]
        if any(ids):
            if (
                len(set(ids)) != 3
                or item.control != case.trace
                or not set(ids) <= traces.keys()
                or item.factor not in {"mode", "ranking"}
            ):
                raise ToolError("INTERVENTION_BINDING", "invalid")
            designs = []
            for key in ids:
                assert key is not None
                data = traces[key]
                design = data.get("intervention")
                if not design or data["gaps"] or design["family"] != case.family:
                    raise ToolError("INTERVENTION_UNOBSERVED", "invalid")
                designs.append(design)
                evidence.append(
                    evaluate(case.expected, project_trace(data, case.family), 50, case.family)
                )
            a, b, c = designs
            changed = {k for k in a.keys() | b.keys() if a.get(k) != b.get(k)}
            ordered = [traces[k]["started"] for k in ids if k]
            if (
                a == c
                and changed == {item.factor}
                and ordered[0] < ordered[1] < ordered[2]
                and [r["verdict"] for r in evidence] == ["fail", "pass", "fail"]
            ):
                conclusion = "controlled_reversal"
            else:
                conclusion = "inconclusive"
        data = dict(
            finding=item.model_dump(mode="json"),
            classification=conclusion,
            attribution="unresolved",
            outcomes=evidence,
            qualification="A reversal supports a hypothesis within this comparison only.",
            fingerprints={str(k): digest(v) for k, v in traces.items()},
        )
        key = uuid5(self.project, digest(data))
        for trace in traces:
            self.pin(trace, "finding/" + str(key))
        return self.put(db.FINDINGS, data, key, incident=item.incident, kind=conclusion)

    def promote(self, item: Promote) -> dict[str, Any]:
        incident = self.get(db.INCIDENTS, item.incident)
        case = Incident.model_validate(incident.payload["incident"])
        good = project_trace(self.get(db.TRACES, item.good).payload, case.family)
        score = evaluate(case.expected, good, 50, case.family)
        if (
            item.good == case.trace
            or score["verdict"] != "pass"
            or incident.payload["score"]["verdict"] != "fail"
        ):
            raise ToolError("REGRESSION_CONTROLS_UNPROVEN", "conflict")
        revision = Revision(
            name=item.name,
            family=case.family,
            split="regression",
            rubric=item.rubric,
            cases=[
                Case(
                    name=item.name,
                    cluster=item.cluster,
                    stratum=case.symptom,
                    traces={"failure": case.trace, "control": item.good},
                    oracle=case.expected,
                    critical=True,
                    provenance=incident.fingerprint,
                )
            ],
        )
        dataset = self.revision(revision)
        data = dict(
            incident=str(item.incident),
            dataset=str(dataset),
            cutoff=50,
            failing=incident.payload["score"],
            passing=score,
            attribution="unresolved",
        )
        self.put(
            db.REGRESSIONS,
            data,
            uuid5(self.project, digest(data)),
            incident=item.incident,
            dataset=dataset,
        )
        return data
