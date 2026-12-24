"""Offline replay, shadow comparison and quality evidence for Stage 34 routing.

Replay and shadow re-decide retained requests. They measure eligibility and price ceilings, not
answer quality: nothing is sent, and no other model ever produced an answer to compare.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from pydantic import ValidationError

from buildlens.application.routing import StoredDecision
from buildlens.application.tools import ToolError
from buildlens.domain.routing import (
    Contract,
    Digest,
    ModelKey,
    QualityEvidence,
    RouteDecision,
    TaskClass,
)

MEASURES = (
    "Eligibility and price ceilings only. Answer quality is not measured: "
    "no other model was called."
)


class ModelArm(Contract):
    """The generation model an experiment arm varied. An arm without it proves nothing here."""

    model_key: ModelKey
    config_profile_digest: Digest
    task: TaskClass
    contract_digest: Digest


def evidence_of(
    experiment: UUID, registration: dict[str, Any], split: str, report: dict[str, Any], at: datetime
) -> QualityEvidence:
    """Evidence for the second arm of a finished paired comparison between two models.

    Experiments that vary retrieval, skills or anything else are refused. Their success says
    nothing about a generation model, and the caller cannot supply the model name instead."""
    arms = registration.get("arms") or []
    try:
        models = [ModelArm.model_validate(arm.get("generation_model")) for arm in arms]
    except ValidationError:
        models = []
    if (
        len(models) != 2
        or models[0].task != models[1].task
        or models[0].contract_digest != models[1].contract_digest
        or models[0].config_profile_digest == models[1].config_profile_digest
    ):
        raise ToolError("EVIDENCE_NOT_MODEL_COMPARISON", "invalid")
    if report.get("unresolved") != 0:
        raise ToolError("EVIDENCE_INCOMPLETE", "conflict")
    candidate = models[1]
    value: QualityEvidence = QualityEvidence.model_validate(
        dict(
            id=uuid4(),
            model_key=candidate.model_key,
            config_profile_digest=candidate.config_profile_digest,
            task=candidate.task,
            contract_digest=candidate.contract_digest,
            experiment=experiment,
            split=split,
            decision=report["decision"],
            clusters=report["paired_clusters"],
            estimator=report.get("estimator"),
            recorded_at=at,
        )
    )
    return value


def _group() -> dict[str, Any]:
    return dict(
        decisions=0,
        same=0,
        changed=0,
        newly_refused=0,
        newly_routed=0,
        ceiling_usd_before=Decimal(0),
        ceiling_usd_after=Decimal(0),
        unknown_ceilings_before=0,
        unknown_ceilings_after=0,
        sends=0,
        actual_usd=Decimal(0),
        sends_with_unknown_cost=0,
    )


def _ceiling(decision: RouteDecision) -> Decimal | None:
    chosen = decision.candidate(decision.selected)
    return chosen.ceiling_usd if chosen else None


def compare(pairs: Sequence[tuple[StoredDecision, RouteDecision]]) -> dict[str, Any]:
    """Per-task differences between retained choices and alternative ones. Sums cover known
    prices only; the unknown counts say how much of each sum is missing."""
    tasks: dict[str, dict[str, Any]] = {}
    changes = []
    for stored, other in pairs:
        before = stored.decision
        group = tasks.setdefault(before.request.task, _group())
        group["decisions"] += 1
        for name, decision in (("before", before), ("after", other)):
            if decision.selected is not None:
                ceiling = _ceiling(decision)
                if ceiling is None:
                    group[f"unknown_ceilings_{name}"] += 1
                else:
                    group[f"ceiling_usd_{name}"] += ceiling
        for usage in stored.usage:
            group["sends"] += 1
            if usage.actual_usd is None:
                group["sends_with_unknown_cost"] += 1
            else:
                group["actual_usd"] += usage.actual_usd
        if other.selected == before.selected:
            group["same"] += 1
            continue
        group[
            "newly_refused"
            if other.selected is None
            else "newly_routed"
            if before.selected is None
            else "changed"
        ] += 1
        pinned = other.candidate(before.selected)
        changes.append(
            dict(
                decision=str(stored.id),
                task=before.request.task,
                before=before.selected,
                after=other.selected,
                reason=other.reason,
                previous_model_rejections=list(pinned.reasons) if pinned else [],
            )
        )
    return dict(
        decisions=len(pairs),
        tasks={
            task: {
                key: str(value) if isinstance(value, Decimal) else value
                for key, value in group.items()
            }
            for task, group in sorted(tasks.items())
        },
        changes=changes,
        measures=MEASURES,
    )


def replay(
    decisions: Sequence[StoredDecision], redecide: Callable[[RouteDecision], RouteDecision]
) -> dict[str, Any]:
    return compare([(item, redecide(item.decision)) for item in decisions if not item.shadow_of])


def shadow_comparison(
    decisions: Sequence[StoredDecision], shadows: Sequence[StoredDecision]
) -> dict[str, Any]:
    """Pair each retained choice with what the shadow policy would have chosen at the time."""
    base = {item.id: item for item in decisions}
    return compare(
        [
            (base[item.shadow_of], item.decision)
            for item in shadows
            if item.shadow_of is not None and item.shadow_of in base
        ]
    )
