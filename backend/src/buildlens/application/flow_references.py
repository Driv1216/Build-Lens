"""Who uses a symbol, and what it uses, from the persisted reference index of a flow run.

Every answer carries the reasons the list may be incomplete. ``complete_in_model`` means that no
unresolved name, dynamic call or unread language in this graph could be another use; code outside
the repository, reflection and generated code are never visible, so nothing here says "unused".
"""

from __future__ import annotations

from typing import Any, Protocol
from uuid import UUID

from buildlens.application.errors import PrerequisiteError
from buildlens.application.flow import FlowIntegrityError, FlowNotFoundError, FlowService
from buildlens.application.flow_trace import absence_reasons
from buildlens.application.tracing import traced
from buildlens.domain.flow import FlowNode, FlowRun
from buildlens.domain.flow_references import KINDS, ReferenceIndex, SymbolReference

MAX_REFERENCES = 200
NOTE = "References in the static model. An empty list is not proof that a symbol is unused."
_KINDS = frozenset(KINDS.values())
_TIERS = ("observed", "derived", "inferred", "unknown")


class ReferenceStore(Protocol):
    def reference_header(self, run: FlowRun) -> ReferenceIndex: ...
    def references(
        self,
        run: FlowRun,
        key: str,
        *,
        incoming: bool,
        kinds: tuple[str, ...],
        tiers: tuple[str, ...],
        after: int,
        limit: int,
    ) -> tuple[list[tuple[int, SymbolReference]], dict[str, dict[str, int]]]: ...
    def verify_references(self, run: FlowRun, items: list[SymbolReference]) -> list[str]: ...
    def declarations(self, run: FlowRun, symbol: str, limit: int) -> list[FlowNode]: ...
    def undeclared_languages(self, run: FlowRun, symbol: str) -> list[str]: ...
    def nodes(self, run_id: UUID, keys: list[str]) -> dict[str, FlowNode]: ...


class FlowReferenceService:
    def __init__(self, flow: FlowService, store: ReferenceStore) -> None:
        self._flow, self._store = flow, store

    @traced("flow_references.find")
    def find(
        self,
        project_id: UUID,
        snapshot_id: UUID,
        run_id: UUID | None,
        symbol: str,
        *,
        incoming: bool = True,
        kinds: tuple[str, ...] = (),
        tier: str | None = None,
        after: int = -1,
        limit: int = 50,
    ) -> dict[str, Any]:
        """References to ``symbol`` (or from it). ``symbol`` is a flow node key, a catalog key
        (``symbol:<identity>``) or a name; an ambiguous name returns its candidates and no list."""
        if not 1 <= limit <= MAX_REFERENCES or set(kinds) - _KINDS or tier not in (None, *_TIERS):
            raise PrerequisiteError("Reference query is out of bounds.")
        run, reasons = self._flow.select(project_id, snapshot_id, run_id)
        header = self._store.reference_header(run)
        base: dict[str, Any] = {
            "contract": header.contract,
            "run_id": str(run.id),
            "graph_digest": run.graph_digest,
            "freshness_reasons": list(reasons),
            "direction": "in" if incoming else "out",
            "symbol": None,
            "candidates": [],
            "items": [],
            "counts": {},
            "next": None,
            "note": NOTE,
        }
        found = self._store.declarations(run, symbol, 21)
        if not found:
            languages = self._store.undeclared_languages(run, symbol)
            if not languages:
                raise FlowNotFoundError("Symbol not found in the flow model.")
            return {
                **base,
                "completeness": _completeness(
                    [f"LANGUAGE_NOT_COVERED:{name}" for name in languages], 0
                ),
            }
        if len(found) > 1:
            return {
                **base,
                "candidates": [_node(n) for n in found[:20]],
                "completeness": _completeness(["SYMBOL_AMBIGUOUS"], 0),
            }
        node = found[0]
        rows, counts = self._store.references(
            run,
            node.key,
            incoming=incoming,
            kinds=kinds,
            tiers=_TIERS[: _TIERS.index(tier) + 1] if tier else (),
            after=after,
            limit=limit + 1,
        )
        page = rows[:limit]
        failures = self._store.verify_references(run, [r for _, r in page])
        if failures:
            raise FlowIntegrityError(failures)
        others = self._store.nodes(
            run.id, sorted({r.source_key if incoming else r.target_key for _, r in page})
        )
        items = []
        for _, r in page:
            key = r.source_key if incoming else r.target_key
            items.append(
                {
                    **(_node(others[key]) if key in others else {"key": key}),
                    "kind": r.kind,
                    "tier": r.tier,
                    "conditions": list(r.conditions),
                    "sites": r.sites,
                    "lines": list(r.lines),
                    "edges": list(r.edges),
                    "edge_count": r.edge_count,
                    "itself": r.source_key == r.target_key,
                }
            )
        return {
            **base,
            "symbol": _node(node),
            "items": items,
            "counts": counts,
            "next": page[-1][0] if len(rows) > limit else None,
            "completeness": self._incoming_gaps(run, node, header, counts)
            if incoming
            else _outgoing_gaps(node),
        }

    @staticmethod
    def _incoming_gaps(
        run: FlowRun, node: FlowNode, header: ReferenceIndex, counts: dict[str, dict[str, int]]
    ) -> dict[str, Any]:
        named = (header.unresolved.get("names") or {}).get(_family_of(node)) or {}
        possible = int(named.get(node.label) or 0)
        reasons = absence_reasons(
            node,
            run.coverage,
            dynamic=set(header.unresolved.get("dynamic") or []),
            unresolved=possible,
            held="value" in counts,
        )
        return _completeness(reasons, possible)


def _family_of(node: FlowNode) -> str:
    from buildlens.application.flow_trace import language_family

    return language_family(str(node.attributes.get("language") or ""))


def _outgoing_gaps(node: FlowNode) -> dict[str, Any]:
    reasons = [
        *(["SCOPE_TRUNCATED"] if node.attributes.get("truncated") else []),
        *(["PLACEHOLDER"] if node.attributes.get("placeholder") else []),
        "UNRESOLVED_CALLSITES_ARE_FLOW_GAPS",
    ]
    return _completeness(reasons, len(node.attributes.get("unresolved_references") or []))


def _completeness(reasons: list[str], possible: int) -> dict[str, Any]:
    return {
        "verdict": "incomplete" if reasons else "complete_in_model",
        "reasons": reasons,
        "possible_unresolved_uses": possible,
    }


def _node(node: FlowNode) -> dict[str, Any]:
    return {
        "key": node.key,
        "label": node.label,
        "locator": node.locator,
        "identity": node.attributes.get("identity"),
        "language": node.attributes.get("language"),
        "declaration": node.attributes.get("kind"),
    }
