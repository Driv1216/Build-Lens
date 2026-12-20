"""Approved one-input interventions and at most three fresh-fixture witness reductions."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid5

from buildlens.application.runtime_localization import browser_divergences
from buildlens.application.runtime_reproduction import (
    freeze,
    input_intervention,
    minimization_variants,
)
from buildlens.application.tools import ToolError, Work
from buildlens.application.tracing import traced
from buildlens.domain.runtime_exploration import RuntimePropertyBinding, ServiceJob
from buildlens.domain.source import digest


def failure_signature(report: dict[str, Any]) -> tuple[tuple[str, str, str], ...]:
    signatures = []
    for prop in report.get("properties", []):
        if prop.get("status") != "observed_divergence":
            continue
        boundaries = {o["id"]: o["property"] for o in prop["observations"]}
        signatures.append((prop["property"], boundaries[prop["from"]], boundaries[prop["to"]]))
    return tuple(sorted(signatures))


class ReproductionVariants:
    def __init__(self, diagnostics: Any, captures: Any) -> None:
        self.diagnostics, self.captures = diagnostics, captures

    def preview(
        self,
        project: UUID,
        run: UUID,
        source: UUID,
        bindings: tuple[RuntimePropertyBinding, ...],
        optional: tuple[str, ...],
        input_step: str | None,
        value: str,
    ) -> dict[str, Any]:
        state = self.diagnostics.builds.store.get(project, run)
        record = next((r for r in state.diagnostics if r.id == source), None)
        if record is None or not isinstance(record.job, ServiceJob):
            raise ToolError("RUNTIME_SOURCE_ATTEMPT_MISSING", "invalid")
        capture = self.captures(record)
        if capture["scope"]["checkpoint"] != state.checkpoint:
            raise ToolError("RUNTIME_VARIANT_SOURCE_CHANGED", "conflict")
        original = freeze(record.job, capture)
        report = browser_divergences(original, bindings, capture)
        signature = failure_signature(report)
        if not signature:
            raise ToolError("RUNTIME_REPRODUCIBLE_FAILURE_REQUIRED", "invalid")
        jobs: tuple[ServiceJob, ...]
        if input_step is not None:
            if optional:
                raise ToolError("RUNTIME_ONE_FACTOR_REQUIRED", "invalid")
            jobs = (input_intervention(original, input_step, value),)
        else:
            if not optional:
                raise ToolError("RUNTIME_OPTIONAL_STEPS_REQUIRED", "invalid")
            jobs = minimization_variants(original, optional)
        body = {
            "source": str(source),
            "source_digest": record.receipt.observations,
            "checkpoint": state.checkpoint,
            "generation": state.generation,
            "bindings": [p.model_dump(mode="json") for p in bindings],
            "signature": signature,
            "kind": "intervention" if input_step else "minimization",
            "jobs": [job.model_dump(mode="json") for job in jobs],
            "fresh_fixture_each_attempt": True,
            "max_attempts": len(jobs),
        }
        return {"body": body, "confirmation": digest(body)}

    @traced("runtime_variants.run")
    def run(
        self,
        project: UUID,
        run: UUID,
        request: UUID,
        approved: dict[str, Any],
        confirmation: str,
        work: Work,
    ) -> dict[str, Any]:
        if digest(approved) != confirmation:
            raise ToolError("RUNTIME_VARIANT_PREVIEW_CHANGED", "conflict")
        bindings = tuple(RuntimePropertyBinding.model_validate(p) for p in approved["bindings"])
        results = []
        kept = None
        for index, raw in enumerate(approved["jobs"]):
            if index >= 3:
                raise ToolError("RUNTIME_MINIMIZATION_LIMIT", "denied")
            work.remaining()
            operation = uuid5(request, "variant:" + str(index))
            state = self.diagnostics.builds.store.get(project, run)
            if state.checkpoint != approved["checkpoint"]:
                raise ToolError("RUNTIME_VARIANT_SOURCE_CHANGED", "conflict")
            job = ServiceJob.model_validate(raw)
            state = self.diagnostics.run(
                project, run, approved["generation"] + index * 2, operation, job, work
            )
            record = next((r for r in state.diagnostics if r.id == operation), None)
            if record is None:
                raise ToolError("RUNTIME_VARIANT_RECOVERY_REQUIRED", "conflict")
            capture = self.captures(record)
            try:
                freeze(job, capture)
                report = browser_divergences(job, bindings, capture)
                signature = failure_signature(report)
            except (ToolError, ValueError):
                signature = ()
            same = [list(p) for p in signature] == [list(p) for p in approved["signature"]]
            results.append(
                {
                    "attempt": str(operation),
                    "receipt": record.receipt.observations,
                    "same_failure": same,
                    "revision": approved["checkpoint"],
                }
            )
            if not same:
                return {
                    "status": "mixed_or_unresolved",
                    "attempts": results,
                    "kept": None,
                    "causal_attribution": "unresolved",
                }
            kept = job.model_dump(mode="json")
        return {
            "status": "same_failure_reproduced",
            "attempts": results,
            "kept": kept,
            "causal_attribution": "unresolved",
            "qualification": "One-factor observations do not exclude surviving alternatives",
        }
