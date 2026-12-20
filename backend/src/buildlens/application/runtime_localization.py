"""Deterministic discrimination and conservative first-divergence localization.

This policy has no provider I/O and never treats workload trace IDs as independent correlation.
"""

import base64
import json
from dataclasses import dataclass
from itertools import combinations
from uuid import UUID, uuid5

from buildlens.application.tools import ToolError
from buildlens.application.tracing import traced
from buildlens.domain.runtime_exploration import (
    Probe,
    RuntimeObservation,
    RuntimePropertyBinding,
    ServiceJob,
)
from buildlens.domain.source import digest


@dataclass(frozen=True)
class Prediction:
    hypothesis: str
    probe: str
    value: str
    strength: int


def select_probe(
    probes: tuple[Probe, ...],
    predictions: tuple[Prediction, ...],
    surviving: frozenset[str],
    attempted: frozenset[str],
) -> Probe | None:
    ranked = []
    for probe in probes:
        if probe.id in attempted:
            continue
        values = {
            p.hypothesis: p
            for p in predictions
            if p.probe == probe.id and p.hypothesis in surviving
        }
        distinctions = sum(a.value != b.value for a, b in combinations(values.values(), 2))
        strength = min((p.strength for p in values.values()), default=0)
        ranked.append((-distinctions, -strength, probe.cost, probe.id, probe))
    return min(ranked, key=lambda item: item[:4])[-1] if ranked else None


@traced("runtime_localization.first_divergence")
def first_divergence(
    observations: tuple[RuntimeObservation, ...], boundaries: tuple[str, ...]
) -> dict[str, object]:
    """Report the earliest measured mismatch; missing/ambiguous boundaries remain gaps."""
    ordered = sorted(observations, key=lambda o: o.sequence)
    gaps = []
    previous = None
    for boundary in boundaries:
        matches = [
            o
            for o in ordered
            if o.property == boundary
            and o.authenticated
            and o.observer in {"host", "browser", "supervisor"}
        ]
        if len(matches) != 1:
            gaps.append(boundary)
            previous = None
            continue
        current = matches[0]
        if previous is not None:
            comparable = (
                current.attempt,
                current.revision,
                current.environment,
                current.step,
                current.relationship,
            ) == (
                previous.attempt,
                previous.revision,
                previous.environment,
                previous.step,
                previous.relationship,
            )
            if not comparable or current.relationship is None:
                gaps.append(f"unpaired:{previous.property}:{boundary}")
            elif current.value_digest != previous.value_digest:
                return {
                    "status": "observed_divergence",
                    "from": str(previous.id),
                    "to": str(current.id),
                    "gaps": gaps,
                    "attribution": "unresolved",
                    "first_supported": not gaps,
                }
        previous = current
    return {
        "status": "unresolved" if gaps else "no_measured_divergence",
        "gaps": gaps,
        "attribution": "unresolved",
    }


@traced("runtime_localization.browser_divergences")
def browser_divergences(
    job: ServiceJob, bindings: tuple[RuntimePropertyBinding, ...], capture: dict[str, object]
) -> dict[str, object]:
    """Compare operator-bound inputs and protected values without inventing missing hops."""
    scope = capture.get("scope")
    if (
        not isinstance(scope, dict)
        or capture.get("vm_stopped") is not True
        or capture.get("outcome") != "exit"
        or capture.get("code") != 0
        or capture.get("truncated")
    ):
        return {"status": "unresolved", "gaps": ["ATTEMPT_INCOMPLETE"], "attribution": "unresolved"}
    try:
        observed = json.loads(base64.b64decode(str(capture.get("stdout", "")), validate=True))
        attempt = UUID(str(capture["execution"]))
        if (
            not isinstance(observed, dict)
            or observed.get("observer") != "protected_browser"
            or observed.get("renderer_isolation") is not True
            or observed.get("completed_actions", [])[: len(job.scenario.actions)]
            != [a.id for a in job.scenario.actions]
        ):
            raise ValueError("Incomplete observer")
        values = observed["values"]
        if not isinstance(values, dict):
            raise ValueError("Invalid observations")
    except (ValueError, TypeError, KeyError):
        return {
            "status": "unresolved",
            "gaps": ["PROTECTED_OBSERVATIONS_MISSING"],
            "attribution": "unresolved",
        }
    actions = {a.id: a for a in job.scenario.actions}
    if job.scenario.exploration:
        from buildlens.application.runtime_reproduction import read_observation

        try:
            read_observation(job, capture)
        except ToolError:
            return {"status": "unresolved", "gaps": ["RUNTIME_JOURNAL_INVALID"]}
        actions.update({p.action.id: p.action for p in job.scenario.exploration.probes})
    properties: list[dict[str, object]] = []
    for binding in bindings:
        action = actions.get(binding.input_step)
        observed_action = actions.get(binding.observed_step)
        if (
            action is None
            or action.kind != "fill"
            or binding.observed_step not in values
            or (
                binding.observed_step != "datastore"
                and (observed_action is None or observed_action.kind != "dom")
            )
        ):
            properties.append(
                {
                    "property": binding.name,
                    "status": "unresolved",
                    "gaps": ["PROPERTY_BINDING_UNSUPPORTED"],
                }
            )
            continue
        relationship = uuid5(attempt, "property:" + binding.name)
        shared = {
            "attempt": attempt,
            "revision": str(scope["checkpoint"]),
            "environment": str(scope["environment"]),
            "step": binding.name,
            "service_generation": uuid5(attempt, "generation:1"),
            "relationship": relationship,
            "authenticated": True,
        }
        input_observation = RuntimeObservation(
            id=uuid5(relationship, "input"),
            sequence=1,
            service="fixture",
            observer="host",
            property="submitted",
            digest=digest(action.model_dump(mode="json")),
            value_digest=digest(action.value),
            **shared,
        )
        actual = RuntimeObservation(
            id=uuid5(relationship, "observed"),
            sequence=2,
            service="datastore" if binding.observed_step == "datastore" else "frontend",
            observer="supervisor" if binding.observed_step == "datastore" else "browser",
            property="observed",
            digest=digest(observed),
            value_digest=digest(values[binding.observed_step]),
            **{
                **shared,
                "service_generation": uuid5(
                    attempt,
                    "datastore:after-restart"
                    if binding.observed_step == "datastore"
                    else "frontend:1",
                ),
            },
        )
        measured = [input_observation]
        gaps = ["REQUEST_FIELD_NOT_OBSERVED", "RESPONSE_FIELD_NOT_OBSERVED"]
        if binding.request_step and binding.field:
            events = observed.get("boundaries", [])
            requests = [
                e
                for e in events
                if e.get("step") == binding.request_step
                and e.get("boundary") == "request"
                and binding.field in e.get("fields", {})
            ]
            responses = [
                e
                for e in events
                if e.get("step") == binding.request_step
                and e.get("boundary") == "response"
                and binding.field in e.get("fields", {})
            ]
            order = observed.get("value_sequences", {})
            if (
                len(requests) == len(responses) == 1
                and requests[0].get("relationship") == responses[0].get("relationship")
                and order.get(binding.input_step, 2**31)
                < requests[0]["sequence"]
                < responses[0]["sequence"]
                < order.get(binding.observed_step, 0)
            ):
                for position, (boundary, event) in enumerate(
                    zip(("request", "response"), (requests[0], responses[0]), strict=True), 2
                ):
                    measured.append(
                        RuntimeObservation(
                            id=uuid5(relationship, boundary),
                            sequence=position,
                            service="backend",
                            observer="browser",
                            property=boundary,
                            digest=digest(event),
                            value_digest=event["fields"][binding.field],
                            **shared,
                        )
                    )
                gaps = []
            else:
                gaps = ["REQUEST_RESPONSE_CORRELATION_AMBIGUOUS_OR_MISSING"]
        actual = actual.model_copy(update={"sequence": len(measured) + 1})
        measured.append(actual)
        result = first_divergence(
            tuple(measured),
            ("submitted", "request", "response", "observed")
            if not gaps
            else ("submitted", "observed"),
        )
        properties.append(
            {
                "property": binding.name,
                **result,
                "first_supported": not gaps and result.get("first_supported", False),
                "coverage_gaps": gaps,
                "observations": [o.model_dump(mode="json") for o in measured],
                "binding_authority": "operator",
                "source_terms": list(binding.source_terms),
            }
        )
    return {
        "status": "observed_divergence"
        if any(p.get("status") == "observed_divergence" for p in properties)
        else "unresolved",
        "revision": scope["checkpoint"],
        "attempt": str(attempt),
        "variant": observed.get("variant", "standard"),
        "requires_uninstrumented_corroboration": observed.get("variant") == "fastapi_boundary.v1",
        "properties": properties,
        "gaps": [] if bindings else ["INDEPENDENT_PROPERTY_BINDING_REQUIRED"],
        "attribution": "unresolved",
    }
