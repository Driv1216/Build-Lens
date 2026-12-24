"""Persisted flow references: written with the graph they project, read a page at a time.

A run published before ``flow-references.v1`` has no rows; its index is projected from its edges
on each read and never written, so retained runs are not changed.
"""

from __future__ import annotations

from collections import defaultdict
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from buildlens.application.flow_trace import unresolved_uses
from buildlens.domain.extractors import SYNTAX_ONLY_LANGUAGES, UNSUPPORTED_SOURCE_LANGUAGES
from buildlens.domain.flow import FlowNode, FlowRun
from buildlens.domain.flow_references import (
    KINDS,
    ReferenceIndex,
    SymbolReference,
    project_references,
)
from buildlens.infrastructure.persistence.flow import SqlAlchemyFlowStore, _node
from buildlens.infrastructure.persistence.models import (
    ArtifactAnalysisRecord,
    FlowEdgeRecord,
    FlowNodeRecord,
    FlowReferenceIndexRecord,
    FlowSymbolReferenceRecord,
    SymbolRecord,
)


def _reference(row: FlowSymbolReferenceRecord) -> SymbolReference:
    return SymbolReference(
        row.source_key,
        row.target_key,
        row.kind,
        row.tier,
        tuple(row.conditions),
        row.sites,
        tuple(row.lines),
        tuple(row.edges),
        row.edge_count,
    )


class SqlAlchemyFlowReferenceStore:
    def __init__(self, session_factory: sessionmaker[Session], flow: SqlAlchemyFlowStore) -> None:
        self._session_factory, self._flow = session_factory, flow

    def _projected(self, run: FlowRun) -> ReferenceIndex:
        nodes, edges = self._flow.graph(run.id)
        return project_references(
            run.graph_digest or "", nodes, edges, unresolved_uses(nodes, edges)
        )

    def reference_header(self, run: FlowRun) -> ReferenceIndex:
        with self._session_factory() as session:
            row = session.get(FlowReferenceIndexRecord, run.id)
            if row is not None and row.graph_digest == run.graph_digest:
                return ReferenceIndex(row.contract, row.graph_digest, (), dict(row.unresolved))
        return self._projected(run)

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
    ) -> tuple[list[tuple[int, SymbolReference]], dict[str, dict[str, int]]]:
        """One page in index order and the counts of all references of ``key`` by kind and tier."""
        record = FlowSymbolReferenceRecord
        counts: dict[str, dict[str, int]] = defaultdict(dict)
        with self._session_factory() as session:
            if session.get(FlowReferenceIndexRecord, run.id) is None:
                every = [
                    (i, r)
                    for i, r in enumerate(self._projected(run).references)
                    if (r.target_key if incoming else r.source_key) == key
                ]
                for _, r in every:
                    counts[r.kind][r.tier] = counts[r.kind].get(r.tier, 0) + 1
                chosen = [
                    (i, r)
                    for i, r in every
                    if i > after
                    and (not kinds or r.kind in kinds)
                    and (not tiers or r.tier in tiers)
                ]
                return chosen[:limit], dict(counts)
            own = (
                record.flow_run_id == run.id,
                (record.target_key if incoming else record.source_key) == key,
            )
            for kind, tier, count in session.execute(
                select(record.kind, record.tier, func.count())
                .where(*own)
                .group_by(record.kind, record.tier)
                .order_by(record.kind, record.tier)
            ):
                counts[kind][tier] = count
            query = select(record).where(*own, record.ordinal > after)
            if kinds:
                query = query.where(record.kind.in_(kinds))
            if tiers:
                query = query.where(record.tier.in_(tiers))
            rows = session.scalars(query.order_by(record.ordinal).limit(limit)).all()
            return [(row.ordinal, _reference(row)) for row in rows], dict(counts)

    def verify_references(self, run: FlowRun, items: list[SymbolReference]) -> list[str]:
        """Each witness edge must exist unchanged and say what the reference says."""
        wanted = sorted({key for r in items for key in r.edges})
        failures = self._flow.verify(run, [], wanted) if wanted else []
        edge = FlowEdgeRecord
        with self._session_factory() as session:
            stored = {
                e.edge_key: e
                for e in session.scalars(
                    select(edge).where(edge.flow_run_id == run.id, edge.edge_key.in_(wanted))
                )
            }
            owners = {
                e.target_key: e.source_key
                for e in session.scalars(
                    select(edge).where(
                        edge.flow_run_id == run.id,
                        edge.relation == "contains_callsite",
                        edge.target_key.in_([e.source_key for e in stored.values()]),
                    )
                )
            }
        for r in items:
            for key in r.edges:
                e = stored.get(key)
                if (
                    e is None
                    or e.target_key != r.target_key
                    or KINDS.get(e.relation) != r.kind
                    or owners.get(e.source_key, e.source_key) != r.source_key
                ):
                    failures.append(f"REFERENCE_WITNESS_MISMATCH:{key}")
        return failures

    def declarations(self, run: FlowRun, symbol: str, limit: int) -> list[FlowNode]:
        """Functions and classes meant by a node key, ``symbol:<identity>`` or a name."""
        node = FlowNodeRecord
        with self._session_factory() as session:
            if symbol.startswith(("scope:", "tsclass:")):
                found = session.get(node, (run.id, symbol))
                return [_node(found)] if found else []
            query = select(node).where(node.flow_run_id == run.id, node.kind.in_(DECLARED))
            query = (
                query.where(node.attributes["identity"].astext == symbol.removeprefix("symbol:"))
                if symbol.startswith("symbol:")
                else query.where(node.label == symbol)
            )
            return [
                _node(r) for r in session.scalars(query.order_by(node.node_key).limit(limit)).all()
            ]

    def undeclared_languages(self, run: FlowRun, symbol: str) -> list[str]:
        """Languages without flow evidence that declare ``symbol``, for a name not in the graph."""
        try:
            identity = (
                UUID(symbol.removeprefix("symbol:")) if symbol.startswith("symbol:") else None
            )
        except ValueError:
            return []
        with self._session_factory() as session:
            return sorted(
                language
                for language in session.scalars(
                    select(ArtifactAnalysisRecord.language)
                    .join(
                        SymbolRecord, SymbolRecord.artifact_analysis_id == ArtifactAnalysisRecord.id
                    )
                    .where(
                        SymbolRecord.structural_analysis_id == run.structural_analysis_id,
                        SymbolRecord.stable_identity_id == identity
                        if identity
                        else SymbolRecord.name == symbol,
                    )
                    .distinct()
                )
                if language in SYNTAX_ONLY_LANGUAGES | UNSUPPORTED_SOURCE_LANGUAGES
            )

    def nodes(self, run_id: UUID, keys: list[str]) -> dict[str, FlowNode]:
        node = FlowNodeRecord
        with self._session_factory() as session:
            return {
                r.node_key: _node(r)
                for r in session.scalars(
                    select(node).where(node.flow_run_id == run_id, node.node_key.in_(keys))
                )
            }


DECLARED = ("function", "scope")
