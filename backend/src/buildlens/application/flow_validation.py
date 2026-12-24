"""``flow-validator.v2``: deterministic checks of the facts a model selected from a FlowPackage.

A model returns ids only: a predicate from a closed list, a subject hop, an object hop and the
steps that support it. BuildLens writes the sentence (``flow_claim_text``), so an invented,
reversed or overstated sentence cannot be expressed; what remains to check is that the selected
fact is in the trace:

- ``EDGE_NOT_IN_TRACE``: a cited step is not in the package.
- ``PREDICATE_MISMATCH``: the cited step is a different relation.
- ``DIRECTION_REVERSED``: subject and object are swapped.
- ``ENDPOINT_MISMATCH``: the cited step does not connect these hops.
- ``CHAIN_BROKEN``: a ``reaches`` step does not start where the previous one ended.
- ``CHAIN_NOT_CONTROL_FLOW``: a ``reaches`` step does not pass control on (a mention, a type, an
  unstarted coroutine, a response crossing back to the client).
- ``PATH_REFUTED``: a ``reaches`` chain uses an unreachable or refuted step.
- ``EFFECT_NOT_IN_TRACE``: the cited step has no database effect.
- ``DUPLICATE_CLAIM``, ``GAP_UNKNOWN``, ``DUPLICATE_UNKNOWN`` and the structure codes.

There is no predicate for order, timing or execution. An accepted claim restates the static
trace; it is not a claim of runtime truth, and choosing true facts can still mislead by omission.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from buildlens.application.flow_claim_text import claim_text, gap_text, names
from buildlens.domain.flow import FAMILIES
from buildlens.domain.flow_explanation import (
    CHAIN_PREDICATE,
    CLAIM_STEPS,
    EFFECT_PREDICATE,
    MAX_CLAIMS,
    MAX_UNKNOWNS,
    PREDICATES,
    ExplanationClaim,
)
from buildlens.domain.source import digest

MAX_OUTPUT_BYTES = 64_000

# Relations along which control can pass from the subject to the object.
CONTROL_RELATIONS = frozenset(
    {
        "resolves_to",
        "dispatch_candidate",
        "handled_by",
        "calls_endpoint",
        "issues_request",
        "contains_callsite",
        "invokes",
        "invokes_until_first_await",
        "awaits",
        "iterates",
        "resumes",
        "throws_into",
        "registers",
        "scheduled_by",
        "injects",
        "invokes_callback",
        "constructs",
        "continues_with",
        "enters",
        "renders",
        "reads_property",
        "performs",
        "may_rerun_effect",
        "exits_with",
        "response_boundary",
        "raises_to",
        "crosses_boundary",
    }
)
_LEVELS = {"resolution": "resolution", "invocation": "path", "effect": "effect", "response": "path"}
_CLAIM_KEYS = {"predicate", "subject", "object", "steps"}


@dataclass(frozen=True, slots=True)
class FlowValidation:
    status: str
    claims: tuple[ExplanationClaim, ...]
    unknowns: tuple[str, ...]
    rejection_codes: tuple[str, ...]


class _Rejected(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _Package:
    """Lookups over one package (built once per validation)."""

    def __init__(self, package: dict[str, Any]) -> None:
        self.steps = {s["id"]: s for s in package["steps"]}
        self.gaps = {g["id"]: g for g in package["gaps"]}
        self.effects = {e["step"]: e for e in package["effects"]}
        self.names = names(package)
        self.backward = package["direction"] == "backward"


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate key")
        value[key] = item
    return value


def _claim(p: _Package, ordinal: int, raw: Any) -> ExplanationClaim:
    if not isinstance(raw, dict) or set(raw) != _CLAIM_KEYS:
        raise _Rejected("CLAIM_STRUCTURE")
    predicate, subject, target, ids = (
        raw["predicate"],
        raw["subject"],
        raw["object"],
        raw["steps"],
    )
    chain = predicate == CHAIN_PREDICATE
    if (
        not all(isinstance(v, str) for v in (predicate, subject, target))
        or predicate not in PREDICATES
        or not isinstance(ids, list)
        or not all(isinstance(s, str) for s in ids)
        or len(set(ids)) != len(ids)
        or not (2 <= len(ids) <= CLAIM_STEPS if chain else len(ids) == 1)
    ):
        raise _Rejected("CLAIM_STRUCTURE")
    if any(i not in p.steps for i in ids):
        raise _Rejected("EDGE_NOT_IN_TRACE")
    cited = [p.steps[i] for i in ids]
    effect = None
    if chain:
        _check_chain(cited)
    elif predicate == EFFECT_PREDICATE:
        effect = p.effects.get(ids[0])
        if effect is None:
            raise _Rejected("EFFECT_NOT_IN_TRACE")
    elif cited[0]["predicate"] != predicate:
        raise _Rejected("PREDICATE_MISMATCH")
    actual = (cited[0]["subject"], cited[-1]["object"] or "")
    if (subject, target) != actual:
        raise _Rejected(
            "DIRECTION_REVERSED" if (target, subject) == actual else "ENDPOINT_MISMATCH"
        )
    text = claim_text(predicate, subject, target or None, cited, effect, p.names, p.backward)
    structure = {"predicate": predicate, "subject": subject, "object": target or None, "steps": ids}
    level = "path" if chain else _LEVELS[FAMILIES[cited[0]["predicate"]]]
    return ExplanationClaim(
        ordinal, level, text, tuple(ids), (), digest({**structure, "text": text}), structure
    )


def _check_chain(steps: list[dict[str, Any]]) -> None:
    for before, after in zip(steps, steps[1:], strict=False):
        if before["object"] is None or before["object"] != after["subject"]:
            raise _Rejected("CHAIN_BROKEN")
    if any(s["predicate"] not in CONTROL_RELATIONS or s["object"] is None for s in steps):
        raise _Rejected("CHAIN_NOT_CONTROL_FLOW")
    if any(
        s["reachability"].startswith("unreachable") or s["feasibility"] == "refuted_in_fragment"
        for s in steps
    ):
        raise _Rejected("PATH_REFUTED")


def _unknown(p: _Package, raw: Any) -> str:
    if not isinstance(raw, dict) or set(raw) != {"gap"} or not isinstance(raw["gap"], str):
        raise _Rejected("UNKNOWN_STRUCTURE")
    gap = p.gaps.get(raw["gap"])
    if gap is None:
        raise _Rejected("GAP_UNKNOWN")
    return gap_text(gap, p.steps.get(gap["step"]), p.names)


def validate(raw: str, package: dict[str, Any]) -> FlowValidation:
    """Validate one model output against the exact package that was sent."""
    invalid = FlowValidation("rejected", (), (), ("OUTPUT_INVALID",))
    if not raw or len(raw.encode("utf-8")) > MAX_OUTPUT_BYTES:
        return invalid
    try:
        parsed = json.loads(raw, object_pairs_hook=_unique_pairs)
    except (ValueError, TypeError, RecursionError):
        return invalid
    if (
        not isinstance(parsed, dict)
        or set(parsed) != {"claims", "unknowns"}
        or not isinstance(parsed["claims"], list)
        or not isinstance(parsed["unknowns"], list)
        or len(parsed["claims"]) > MAX_CLAIMS
        or len(parsed["unknowns"]) > MAX_UNKNOWNS
    ):
        return invalid
    p = _Package(package)
    claims: list[ExplanationClaim] = []
    codes: list[str] = []
    for index, item in enumerate(parsed["claims"]):
        try:
            claim = _claim(p, len(claims), item)
            if any(c.claim_digest == claim.claim_digest for c in claims):
                raise _Rejected("DUPLICATE_CLAIM")
            claims.append(claim)
        except _Rejected as rejected:
            codes.append(f"claim{index}:{rejected.code}")
    unknowns: dict[str, str] = {}
    for index, item in enumerate(parsed["unknowns"]):
        try:
            text = _unknown(p, item)
            if item["gap"] in unknowns:
                raise _Rejected("DUPLICATE_UNKNOWN")
            unknowns[item["gap"]] = text
        except _Rejected as rejected:
            codes.append(f"unknown{index}:{rejected.code}")
    stated = tuple(dict.fromkeys(unknowns.values()))
    if not claims:
        status = "insufficient_evidence" if not parsed["claims"] else "rejected"
        return FlowValidation(status, (), stated, tuple(codes))
    status = "accepted_with_rejections" if codes else "accepted"
    return FlowValidation(status, tuple(claims), stated, tuple(codes))
