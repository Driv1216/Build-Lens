"""The sentences BuildLens writes for a selected flow fact (``flow-validator.v2``).

Every predicate has one fixed template, so the wording never depends on a model. Wording is
structural ("has a call to", "may"), never that something ran. The tier, the conditions and the
reachability and feasibility verdicts of the cited steps are always part of the sentence.
"""

from __future__ import annotations

import unicodedata
from collections import Counter
from typing import Any

from buildlens.domain.flow_explanation import CHAIN_PREDICATE, EFFECT_PREDICATE

NAME_CHARS = 120

# ``{s}`` and ``{o}`` are the subject and object of the relation, source to target.
TEMPLATES: dict[str, str] = {
    "resolves_to": "{s} has a call that resolves to {o}",
    "dispatch_candidate": "{s} has a call that may dispatch to {o}, one of the possible overrides",
    "handled_by": "{s} is handled by {o}",
    "calls_endpoint": "{s} is matched to the endpoint {o}",
    "issues_request": "{s} has a call that issues the request {o}",
    "unresolved": "{s} has a call whose target is not known",
    "contains_callsite": "{s} contains the call {o}",
    "invokes": "{s} has a call to {o}",
    "creates_coroutine": "{s} creates a coroutine from {o} without starting its body",
    "creates_generator": "{s} creates a generator from {o} without starting its body",
    "creates_async_generator": "{s} creates an async generator from {o} without starting its body",
    "invokes_until_first_await": "{s} has a call to {o} that proceeds to its first await",
    "awaits": "{s} awaits {o}",
    "iterates": "{s} iterates over {o}",
    "resumes": "{s} resumes the generator {o}",
    "throws_into": "{s} throws into the generator {o}",
    "registers": "{s} registers {o} to be called later",
    "scheduled_by": "{s} schedules {o}",
    "injects": "{s} depends on {o}, which the framework provides",
    "invokes_callback": "{s} passes {o} as a callback that may be called",
    "constructs": "{s} constructs {o}",
    "binds_prop_callback": "{s} receives {o} as a callback prop",
    "continues_with": "{s} may continue with {o}",
    "enters": "{s} enters at {o}",
    "renders": "{s} has {o} in its rendered output",
    "reads_property": "{s} reads the property {o}, which is a getter",
    "references_value": "{s} mentions {o} as a value without calling it",
    "references_type": "{s} mentions {o} as a type",
    "decorated_by": "{s} is decorated by {o}",
    "inherits": "{s} inherits from {o}",
    "performs": "{s} has the operation {o}",
    "on_table": "{s} is an operation on {o}",
    "in_transaction": "{s} is inside the transaction {o}",
    "schedules_render": "{s} updates state through {o}, which may schedule a render",
    "may_rerun_effect": "a state update in {s} may cause the effect {o} to run again",
    "navigates": "{s} may navigate to {o}",
    "may_refetch": "{s} may cause a refetch through {o}",
    "crosses_boundary": "{s} crosses the project boundary at {o}",
    "exits_with": "{s} can end with the outcome {o}",
    "responds": "the outcome {s} may continue at the client request {o}",
    "response_boundary": "{s} is linked to {o} around the sending of the response",
    "raises_to": "{s} can raise to {o}",
    CHAIN_PREDICATE: "{s} is linked to {o} by a chain of {n} steps",
}

# The state of a database operation along the path; the operation itself is ``{o}``.
EFFECTS: dict[str, str] = {
    "staged": "{s} has the operation {o}{t}, staged with no commit found on this path",
    "sent_uncommitted": "{s} has the operation {o}{t}, sent with no commit found on this path",
    "commit_reached": "{s} has the operation {o}{t}; this path reaches a commit, which may raise",
    "commit_reached_session_unknown": (
        "{s} has the operation {o}{t}; this path reaches a commit, "
        "but it is not known to use the same session"
    ),
}

GAPS: dict[str, str] = {
    "unresolved_callsite": "What a call in {h} reaches is not known",
    "callers_not_determinable": "Whether {h} has callers other than those shown is not known",
    "truncated_scope": "{h} was too large to analyse in full, so steps inside it may be missing",
    "opaque_function": "The body of {h} was not analysed, so what it does is not known",
}
GAP_DEFAULT = "The analysis is incomplete at {h}"

_TIERS = {
    "observed": "stated in the source",
    "derived": "derived by static rules",
    "inferred": "inferred, not certain",
    "unknown": "not resolved",
}
_TIER_ORDER = ("observed", "derived", "inferred", "unknown")
_REACHABILITY = {
    "unreachable_static": "in code the model finds unreachable",
    "unreachable_after_non_returning_call": "after a call that does not return",
    "reachable_if_raises": "reached only if an earlier operation raises",
}


def names(package: dict[str, Any]) -> dict[str, str]:
    """A quoted, display-safe name per hop; the path is added where a label is not unique."""
    labels = {h["id"]: _clean(h.get("label") or h.get("kind") or h["id"]) for h in package["hops"]}
    count = Counter(labels.values())
    placed = {
        h["id"]: (labels[h["id"]], _clean(h["locator"]) if h.get("locator") else "")
        for h in package["hops"]
    }
    twice = Counter(placed.values())
    found = {}
    for hop_id, (label, locator) in placed.items():
        text = f"\u201c{label}\u201d"
        if count[label] > 1:
            where = [locator] if locator else []
            if twice[(label, locator)] > 1:
                where.append(hop_id)
            text += f" ({', '.join(where)})"
        found[hop_id] = text
    return found


def _clean(value: object) -> str:
    """Project text made safe to show inside quotes: no controls, bidi marks or quote marks."""
    text = "".join(
        "\ufffd" if unicodedata.category(c).startswith("C") or c in "\u201c\u201d" else c
        for c in str(value)
    )
    text = " ".join(text.split())
    return text if len(text) <= NAME_CHARS else text[: NAME_CHARS - 1] + "\u2026"


def claim_text(
    predicate: str,
    subject: str,
    target: str | None,
    steps: list[dict[str, Any]],
    effect: dict[str, Any] | None,
    named: dict[str, str],
    backward: bool = False,
) -> str:
    values = {
        "s": named[subject],
        "o": named[target] if target else "",
        "n": str(len(steps)),
        "t": "",
    }
    if predicate == EFFECT_PREDICATE and effect is not None:
        tables = [_clean(str(t).removeprefix("db_table:")) for t in effect["tables"]]
        if tables:
            values["t"] = f" on {', '.join(tables)}"
        body = EFFECTS[effect["state"]].format(**values)
    else:
        body = TEMPLATES[predicate].format(**values)
    return f"{_sentence(body)} ({'; '.join(_qualifiers(steps, effect, backward))})."


def gap_text(gap: dict[str, Any], step: dict[str, Any] | None, named: dict[str, str]) -> str:
    hop = gap["hop"] or (step["subject"] if step else None)
    name = named.get(hop, "this trace") if hop else "this trace"
    body = _sentence(GAPS.get(gap["kind"], GAP_DEFAULT).format(h=name))
    reasons = [_clean(r) for r in gap["reasons"]]
    return f"{body} ({', '.join(reasons)})." if reasons else f"{body}."


def _sentence(text: str) -> str:
    return text[:1].upper() + text[1:]


def _qualifiers(
    steps: list[dict[str, Any]], effect: dict[str, Any] | None, backward: bool
) -> list[str]:
    weakest = max((s["tier"] for s in steps), key=_TIER_ORDER.index)
    found = [_TIERS[weakest]]
    if any(s["segment"] for s in steps):
        found.append("one of several alternatives")
    found += dict.fromkeys(
        _REACHABILITY[s["reachability"]] for s in steps if s["reachability"] in _REACHABILITY
    )
    # The last step carries the condition of the whole path to it.
    condition = steps[-1]["path_condition"]
    if condition["terms"]:
        found.append("only under a condition on the path")
    verdict = steps[-1]["feasibility"]
    if verdict == "refuted_in_fragment":
        found.append("the conditions on this path contradict each other")
    elif verdict == "undetermined":
        found.append("whether this path can happen is not determined")
    if backward:
        found.append("conditions on the path were not evaluated")
    conditions = dict.fromkeys(_clean(c) for s in steps for c in s["conditions"])
    if effect:
        conditions |= dict.fromkeys(_clean(c) for c in effect["conditions"])
    if conditions:
        label = "reason" if weakest == "unknown" else "conditions"
        found.append(f"{label}: {', '.join(conditions)}")
    return found
