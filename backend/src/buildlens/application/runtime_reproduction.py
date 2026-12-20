"""Validate protected action journals, freeze witnesses, and bound diagnostic variants."""

from __future__ import annotations

import base64
import json
from itertools import combinations
from typing import Any, cast

from buildlens.application.tools import ToolError
from buildlens.domain.runtime_exploration import BrowserAction, ServiceJob
from buildlens.domain.source import digest


def read_observation(job: ServiceJob, result: dict[str, Any]) -> dict[str, Any]:
    if (
        result.get("vm_stopped") is not True
        or result.get("outcome") != "exit"
        or result.get("code") != 0
        or result.get("truncated")
    ):
        raise ToolError("RUNTIME_ATTEMPT_INCOMPLETE", "conflict")
    try:
        observed = json.loads(base64.b64decode(result["stdout"], validate=True))
        if (
            not isinstance(observed, dict)
            or observed.get("observer") != "protected_browser"
            or observed.get("renderer_isolation") is not True
            or observed.get("browser_children_stopped") is not True
            or not isinstance(observed.get("values"), dict)
        ):
            raise ValueError("Invalid observer")
        completed = observed["completed_actions"]
        setup = [a.id for a in job.scenario.actions]
        if completed[: len(setup)] != setup or len(set(completed)) != len(completed):
            raise ValueError("Invalid action order")
        policy = job.scenario.exploration
        if policy is None:
            if completed != setup:
                raise ValueError("Unadmitted action")
            return observed
        probes = {p.action.id: p for p in policy.probes}
        if (
            len(completed) > len(setup) + policy.max_probes
            or not set(completed[len(setup) :]) <= probes.keys()
        ):
            raise ValueError("Probe limit")
        actions = {a.id: a for a in job.scenario.actions} | {
            key: p.action for key, p in probes.items()
        }
        journal = observed["journal"]
        if not isinstance(journal, list) or len(journal) != len(completed) * 2:
            raise ValueError("Incomplete journal")
        surviving = {p.hypothesis for probe in policy.probes for p in probe.predictions}
        hashes: dict[str, str] = {}
        attempted: set[str] = set()
        for index, key in enumerate(completed):
            intent, observation = journal[index * 2 : index * 2 + 2]
            selected = index >= len(setup)
            if selected:
                ranked = []
                for probe in policy.probes:
                    if probe.action.id in attempted:
                        continue
                    predictions = [p for p in probe.predictions if p.hypothesis in surviving]
                    distinctions = sum(a.value != b.value for a, b in combinations(predictions, 2))
                    ranked.append(
                        (
                            -distinctions,
                            -min((p.strength for p in predictions), default=0),
                            probe.cost,
                            probe.action.id,
                        )
                    )
                if key != min(ranked)[-1]:
                    raise ValueError("Selection policy changed")
            if (
                intent
                != {
                    "kind": "intent",
                    "sequence": index * 2 + 1,
                    "action": key,
                    "request": digest(actions[key].model_dump(mode="json")),
                    "policy": digest(policy.model_dump(mode="json", exclude={"expires_at"})),
                    "evidence": digest(hashes),
                    "selected": selected,
                }
                or observation.get("kind") != "observation"
                or observation.get("sequence") != index * 2 + 2
                or observation.get("action") != key
            ):
                raise ValueError("Intent/evidence scope changed")
            value = observation["value"]
            if key in observed["values"] and value != digest(observed["values"][key]):
                raise ValueError("Observation changed")
            if index < len(policy.prefix_guards) and value != policy.prefix_guards[index]:
                raise ValueError("Prefix guard changed")
            hashes[key] = value
            attempted.add(key)
            if selected:
                for prediction in probes[key].predictions:
                    if prediction.value != value:
                        surviving.discard(prediction.hypothesis)
        if sorted(surviving) != observed.get("surviving"):
            raise ValueError("Hypothesis state changed")
        return observed
    except (ValueError, TypeError, KeyError, IndexError):
        raise ToolError("RUNTIME_JOURNAL_INVALID", "integrity_failed") from None


def freeze(job: ServiceJob, result: dict[str, Any]) -> ServiceJob:
    observed = read_observation(job, result)
    actions = {a.id: a for a in job.scenario.actions}
    if job.scenario.exploration:
        actions.update({p.action.id: p.action for p in job.scenario.exploration.probes})
    scenario = job.scenario.model_dump(mode="json")
    scenario.pop("exploration", None)
    scenario["actions"] = [
        actions[key].model_dump(mode="json") for key in observed["completed_actions"]
    ]
    # Revalidate the whole witness; no expectations are inferred from observations.
    return cast(
        ServiceJob, ServiceJob.model_validate({**job.model_dump(mode="json"), "scenario": scenario})
    )


def input_intervention(job: ServiceJob, step: str, value: str) -> ServiceJob:
    """One explicit input dimension; caller must approve the resulting exact job anew."""
    matches = [a for a in job.scenario.actions if a.id == step and a.kind in {"fill", "select"}]
    if len(matches) != 1 or job.scenario.exploration is not None or matches[0].value == value:
        raise ToolError("RUNTIME_INTERVENTION_UNSUPPORTED", "invalid")
    actions = tuple(
        BrowserAction.model_validate({**a.model_dump(mode="json"), "value": value})
        if a.id == step
        else a
        for a in job.scenario.actions
    )
    scenario = {
        **job.scenario.model_dump(mode="json"),
        "actions": [a.model_dump(mode="json") for a in actions],
    }
    # Registered template JSON boundary; update only an exactly witnessed body.
    from hashlib import sha256

    fields = {}
    changed_fields = {}
    for action in job.scenario.actions:
        field = action.locator.name.removesuffix(" *").lower() if action.locator else ""
        if (
            action.kind == "fill"
            and action.locator
            and action.locator.by == "label"
            and field in {"title", "description"}
        ):
            fields[field] = action.value
            changed_fields[field] = value if action.id == step else action.value
    if fields:
        previous = json.dumps(fields, separators=(",", ":"), ensure_ascii=False).encode()
        updated = json.dumps(changed_fields, separators=(",", ":"), ensure_ascii=False).encode()
        for rule in scenario["traffic"]:
            if (
                rule["method"] in {"POST", "PUT", "PATCH"}
                and rule["body_digest"] == sha256(previous).hexdigest()
            ):
                if len(updated) > rule["request_bytes"]:
                    raise ToolError("RUNTIME_INTERVENTION_BODY_LIMIT", "denied")
                rule["body_digest"] = sha256(updated).hexdigest()
    return cast(
        ServiceJob, ServiceJob.model_validate({**job.model_dump(mode="json"), "scenario": scenario})
    )


def minimization_variants(job: ServiceJob, optional: tuple[str, ...]) -> tuple[ServiceJob, ...]:
    """At most three single-step removals. Every run uses a new native fresh-fixture attempt."""
    if job.scenario.exploration or len(set(optional)) != len(optional) or len(optional) > 3:
        raise ToolError("RUNTIME_MINIMIZATION_LIMIT", "invalid")
    actions = {a.id: a for a in job.scenario.actions}
    if any(key not in actions or actions[key].kind in {"fixture_login", "dom"} for key in optional):
        raise ToolError("RUNTIME_MINIMIZATION_REQUIRED_STEP", "invalid")
    variants = []
    current = job
    for key in optional:
        current = ServiceJob.model_validate(
            {
                **current.model_dump(mode="json"),
                "scenario": {
                    **current.scenario.model_dump(mode="json"),
                    "actions": [
                        a.model_dump(mode="json") for a in current.scenario.actions if a.id != key
                    ],
                },
            }
        )
        variants.append(current)
    return tuple(variants)
