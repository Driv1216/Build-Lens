"""Who uses a symbol (``flow-references.v1``): a compact projection of one flow graph.

A reference joins two declarations: the scope that uses, and the function or class used. Each one
keeps its best tier with that edge's conditions, the number of use sites and the edges it came
from. It adds nothing to the graph, and the lack of a reference is never "unused": the names and
languages the graph could not resolve are stored beside it and returned with every answer.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from buildlens.domain.flow import FlowEdge, FlowNode, tier_rank
from buildlens.domain.flow import ReferenceIndex as ReferenceIndex
from buildlens.domain.flow import SymbolReference as SymbolReference

FLOW_REFERENCES_VERSION = "flow-references.v1"
WITNESS_EDGES = 5
REFERENCE_LINES = 20

# What a relation says the source does with the target.
KINDS = {
    "invokes": "calls",
    "awaits": "calls",
    "invokes_until_first_await": "calls",
    "iterates": "calls",
    "resumes": "calls",
    "throws_into": "calls",
    "creates_coroutine": "calls",
    "creates_generator": "calls",
    "creates_async_generator": "calls",
    "invokes_callback": "calls",
    "dispatch_candidate": "may_call",
    "registers": "registers",
    "binds_prop_callback": "registers",
    "injects": "injects",
    "handled_by": "routes",
    "constructs": "constructs",
    "renders": "renders",
    "reads_property": "reads",
    "references_value": "value",
    "references_type": "type",
    "decorated_by": "decorator",
    "inherits": "base",
}
_DECLARATIONS = ("scope:", "tsclass:")


def project_references(
    graph_digest: str,
    nodes: Mapping[str, FlowNode],
    edges: Iterable[FlowEdge],
    unresolved: dict[str, Any],
) -> ReferenceIndex:
    """The index of one graph. ``unresolved`` is what that graph could not resolve."""
    edges = list(edges)
    owner = {
        e.target_key: e.source_key
        for e in edges
        if e.relation == "contains_callsite" and e.target_key
    }
    grouped: dict[tuple[str, str, str], list[FlowEdge]] = {}
    for e in edges:
        kind = KINDS.get(e.relation)
        if kind is None or not e.target_key or not e.target_key.startswith(_DECLARATIONS):
            continue
        source = owner.get(e.source_key, e.source_key)
        grouped.setdefault((e.target_key, source, kind), []).append(e)
    found = []
    for (target, source, kind), uses in sorted(grouped.items()):
        uses.sort(key=lambda e: (tier_rank(e.tier), e.key))
        # Several edges of one callsite (a call that also constructs) are one site.
        callsites = {e.source_key for e in uses if e.source_key != source}
        direct = [e for e in uses if e.source_key == source]
        lines = {nodes[key].attributes.get("line") for key in callsites if key in nodes} | {
            line for e in direct for line in e.attributes.get("lines") or []
        }
        found.append(
            SymbolReference(
                source,
                target,
                kind,
                uses[0].tier,
                uses[0].conditions,
                len(callsites) + sum(int(e.attributes.get("sites") or 1) for e in direct),
                tuple(sorted(n for n in lines if isinstance(n, int))[:REFERENCE_LINES]),
                tuple(e.key for e in uses[:WITNESS_EDGES]),
                len(uses),
            )
        )
    return ReferenceIndex(FLOW_REFERENCES_VERSION, graph_digest, tuple(found), unresolved)
