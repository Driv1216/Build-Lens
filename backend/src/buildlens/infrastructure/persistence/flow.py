"""PostgreSQL persistence for Stage 15 flow model runs (Milestone B).

Inputs are loaded from PostgreSQL only (zero source reads). Publication follows the Stage 13/14
pattern. Reads re-verify every returned element against its stored digest and every cited row
against the row digest recorded in its evidence item (INV-6); a mismatch fails closed.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import replace
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, text, tuple_
from sqlalchemy.orm import Session, sessionmaker

from buildlens.application.flow import FlowConflictError, FlowIntegrityError, FlowStore
from buildlens.application.flow_inputs import (
    ExportInput,
    FlowInput,
    ImportInput,
    LiteralInput,
    ScopeInput,
    Stage14Element,
    SymbolInput,
    fact_row_digest,
)
from buildlens.application.flow_trace import unresolved_uses
from buildlens.domain.flow import (
    FLOW_MODEL_VERSION,
    FlowBuild,
    FlowDiagnostic,
    FlowEdge,
    FlowEvidenceItem,
    FlowNode,
    FlowRun,
    graph_digest_of,
)
from buildlens.domain.flow_evidence import (
    FlowCallsite,
    FlowEvidenceRun,
    FlowJsxBinding,
    FlowScope,
    callsite_digest,
    jsx_digest,
)
from buildlens.domain.flow_references import ReferenceIndex, project_references
from buildlens.domain.source import digest
from buildlens.domain.structural import SourceSpan
from buildlens.infrastructure.persistence.bulk import bulk_insert
from buildlens.infrastructure.persistence.flow_evidence import SqlAlchemyFlowEvidenceStore
from buildlens.infrastructure.persistence.models import (
    ArchitectureEdgeRecord,
    ArchitectureLiteralRecord,
    ArchitectureNodeRecord,
    ArtifactAnalysisRecord,
    ArtifactExtractionRecord,
    ArtifactRecord,
    ExportReferenceRecord,
    FlowArtifactCoverageRecord,
    FlowCallsiteRecord,
    FlowDiagnosticRecord,
    FlowEdgeRecord,
    FlowEvidenceItemRecord,
    FlowJsxBindingRecord,
    FlowNodeRecord,
    FlowReferenceIndexRecord,
    FlowRunRecord,
    FlowScopeRecord,
    FlowSymbolReferenceRecord,
    FlowTraceRecord,
    ImportReferenceRecord,
    ProjectVersionRecord,
    SemanticCatalogRunRecord,
    SymbolRecord,
)
from buildlens.infrastructure.persistence.semantic import module_config_texts

_STAGE14_NODES = ("client_call", "api_endpoint", "db_table")
_STAGE14_EDGES = ("calls_endpoint", "maps_table")


def _span(r: Any) -> SourceSpan:
    return SourceSpan(r.start_line, r.end_line, r.start_column, r.end_column)


def _callsite(c: FlowCallsiteRecord) -> FlowCallsite:
    return FlowCallsite(
        c.ordinal,
        c.cfg_node,
        dict(c.callee),
        tuple(c.arguments),
        c.awaited,
        _span(c),
        c.start_offset,
        c.end_offset,
        c.text_key,
        tuple(c.copies),
    )


def _jsx(j: FlowJsxBindingRecord) -> FlowJsxBinding:
    return FlowJsxBinding(
        j.ordinal,
        j.cfg_node,
        j.element,
        j.intrinsic,
        j.attribute,
        dict(j.value),
        _span(j),
        j.start_offset,
        j.end_offset,
    )


def _scope(
    r: FlowScopeRecord, callsites: list[FlowCallsite], jsx: list[FlowJsxBinding]
) -> FlowScope:
    return FlowScope(
        r.scope_key,
        r.parent_scope_key,
        r.kind,
        r.callable_kind,
        r.name,
        _span(r),
        r.start_offset,
        r.end_offset,
        r.truncated,
        dict(r.cfg),
        dict(r.summary),
        tuple(callsites),
        tuple(jsx),
        r.owner_symbol_id,
    )


def _run(r: FlowRunRecord) -> FlowRun:
    return FlowRun(
        r.id,
        r.project_id,
        r.project_version_id,
        r.revision,
        r.started_at,
        r.completed_at,
        r.outcome,
        r.flow_evidence_run_id,
        r.evidence_digest,
        r.catalog_run_id,
        r.catalog_digest,
        r.architecture_run_id,
        r.architecture_graph_digest,
        r.structural_analysis_id,
        dict(r.contract),
        r.input_authority_digest,
        r.graph_digest,
        r.portable_digest,
        dict(r.coverage),
        tuple(r.diagnostics),
        r.superseded,
        r.captured_active_flow_run_id,
        r.captured_latest_revision,
        r.failure_code,
    )


def _node(r: FlowNodeRecord) -> FlowNode:
    return FlowNode(r.node_key, r.kind, r.label, r.locator, dict(r.attributes), tuple(r.evidence))


def _edge(r: FlowEdgeRecord) -> FlowEdge:
    return FlowEdge(
        r.edge_key,
        r.relation,
        r.source_key,
        r.target_key,
        r.tier,
        r.rule,
        tuple(r.conditions),
        dict(r.attributes),
        tuple(r.evidence),
    )


def _cited_key(ref: dict[str, Any]) -> tuple[Any, ...] | None:
    """The stored row a citation names, as (table, primary key…); None for file-level facts."""
    table, ids = str(ref.get("table")), dict(ref.get("ids") or {})
    if table in {"flow_callsites", "flow_jsx_bindings"}:
        owner = (UUID(ids["run"]), UUID(ids["artifact_analysis"]), ids["scope"])
        return (table, *owner, int(ids["ordinal"]))
    if table == "flow_scopes":
        return (table, UUID(ids["run"]), UUID(ids["artifact_analysis"]), ids["scope"])
    if table in {"architecture_nodes", "architecture_edges"}:
        return (table, UUID(ids["run"]), ids["key"])
    if table == "import_references":
        return (table, UUID(ids["artifact_analysis"]), int(ids["statement"]), int(ids["item"]))
    return None


def _batches(keys: Iterable[Any], size: int = 1000) -> Iterator[list[Any]]:
    ordered = sorted(keys, key=str)
    for start in range(0, len(ordered), size):
        yield ordered[start : start + size]


def _insert_references(session: Session, run_id: UUID, index: ReferenceIndex) -> None:
    session.add(
        FlowReferenceIndexRecord(
            flow_run_id=run_id,
            contract=index.contract,
            graph_digest=index.graph_digest,
            row_count=len(index.references),
            unresolved=index.unresolved,
            index_digest=index.digest,
        )
    )
    session.flush()
    bulk_insert(
        session,
        FlowSymbolReferenceRecord,
        [
            {
                "flow_run_id": run_id,
                "ordinal": i,
                "source_key": r.source_key,
                "target_key": r.target_key,
                "kind": r.kind,
                "tier": r.tier,
                "conditions": list(r.conditions),
                "sites": r.sites,
                "lines": list(r.lines),
                "edges": list(r.edges),
                "edge_count": r.edge_count,
                "reference_digest": r.digest,
            }
            for i, r in enumerate(index.references)
        ],
    )


class SqlAlchemyFlowStore(FlowStore):
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory
        self._evidence = SqlAlchemyFlowEvidenceStore(session_factory)

    # ----------------------------------------------------------------- inputs

    def load_input(
        self,
        evidence_run: FlowEvidenceRun,
        catalog_run_id: UUID,
        catalog_digest: str,
        architecture_run_id: UUID,
        architecture_graph_digest: str,
    ) -> FlowInput:
        run_id = evidence_run.id
        analysis_id = evidence_run.structural_analysis_id
        with self._session_factory() as session:
            coverage_rows = session.scalars(
                select(FlowArtifactCoverageRecord).where(
                    FlowArtifactCoverageRecord.flow_evidence_run_id == run_id
                )
            ).all()
            by_analysis = {c.artifact_analysis_id: c for c in coverage_rows}
            uncovered = Counter(
                c.language or "unknown" for c in coverage_rows if c.state == "not_applicable"
            )
            callsites: dict[tuple[UUID, str], list[FlowCallsite]] = defaultdict(list)
            for c in session.scalars(
                select(FlowCallsiteRecord)
                .where(FlowCallsiteRecord.flow_evidence_run_id == run_id)
                .order_by(
                    FlowCallsiteRecord.artifact_analysis_id,
                    FlowCallsiteRecord.scope_key,
                    FlowCallsiteRecord.ordinal,
                )
            ):
                callsites[(c.artifact_analysis_id, c.scope_key)].append(_callsite(c))
            jsx: dict[tuple[UUID, str], list[FlowJsxBinding]] = defaultdict(list)
            for j in session.scalars(
                select(FlowJsxBindingRecord)
                .where(FlowJsxBindingRecord.flow_evidence_run_id == run_id)
                .order_by(
                    FlowJsxBindingRecord.artifact_analysis_id,
                    FlowJsxBindingRecord.scope_key,
                    FlowJsxBindingRecord.ordinal,
                )
            ):
                jsx[(j.artifact_analysis_id, j.scope_key)].append(_jsx(j))
            scopes: list[ScopeInput] = []
            for r in session.scalars(
                select(FlowScopeRecord).where(FlowScopeRecord.flow_evidence_run_id == run_id)
            ):
                cov = by_analysis[r.artifact_analysis_id]
                key = (r.artifact_analysis_id, r.scope_key)
                scopes.append(
                    ScopeInput(
                        r.artifact_analysis_id,
                        cov.locator,
                        cov.language or "",
                        _scope(r, callsites.get(key, []), jsx.get(key, [])),
                    )
                )
            scopes.sort(
                key=lambda s: (
                    s.locator,
                    [int(p) if p.isdigit() else -1 for p in s.scope.key.split(".")[1:]],
                )
            )
            locators = {
                a.id: a.locator
                for a in session.scalars(
                    select(ArtifactAnalysisRecord).where(
                        ArtifactAnalysisRecord.structural_analysis_id == analysis_id
                    )
                )
            }
            imports = tuple(
                ImportInput(
                    i.artifact_analysis_id,
                    locators.get(i.artifact_analysis_id, ""),
                    i.owner_symbol_id,
                    i.form,
                    i.from_module,
                    i.name,
                    i.alias,
                    i.level,
                    i.statement_ordinal,
                    i.item_ordinal,
                )
                for i in session.scalars(
                    select(ImportReferenceRecord)
                    .where(ImportReferenceRecord.structural_analysis_id == analysis_id)
                    .order_by(
                        ImportReferenceRecord.artifact_analysis_id,
                        ImportReferenceRecord.statement_ordinal,
                        ImportReferenceRecord.item_ordinal,
                    )
                )
            )
            exports = tuple(
                ExportInput(
                    e.artifact_analysis_id,
                    locators.get(e.artifact_analysis_id, ""),
                    e.kind,
                    e.name,
                    e.local_name,
                    e.source_module,
                    e.ordinal,
                )
                for e in session.scalars(
                    select(ExportReferenceRecord)
                    .where(ExportReferenceRecord.artifact_analysis_id.in_(list(locators)))
                    .order_by(
                        ExportReferenceRecord.artifact_analysis_id, ExportReferenceRecord.ordinal
                    )
                )
            )
            symbols = tuple(
                SymbolInput(
                    s.id,
                    s.artifact_analysis_id,
                    locators.get(s.artifact_analysis_id, ""),
                    s.kind,
                    s.name,
                    s.qualified_name,
                    s.stable_identity_id,
                    s.parent_id,
                    s.exported,
                )
                for s in session.scalars(
                    select(SymbolRecord)
                    .where(SymbolRecord.structural_analysis_id == analysis_id)
                    .order_by(SymbolRecord.id)
                )
            )
            literals = tuple(
                LiteralInput(
                    lit.artifact_analysis_id,
                    locators.get(lit.artifact_analysis_id, ""),
                    lit.ordinal,
                    lit.kind,
                    (lit.start_line, lit.start_column, lit.end_line, lit.end_column),
                )
                for lit in session.scalars(
                    select(ArchitectureLiteralRecord)
                    .join(
                        ArtifactExtractionRecord,
                        ArtifactExtractionRecord.id == ArchitectureLiteralRecord.extraction_id,
                    )
                    .where(
                        ArtifactExtractionRecord.structural_analysis_id == analysis_id,
                        ArchitectureLiteralRecord.kind.in_(["http_call", "url_call"]),
                    )
                )
            )
            processing = session.scalar(
                select(SemanticCatalogRunRecord.processing_run_id).where(
                    SemanticCatalogRunRecord.id == catalog_run_id
                )
            )
            configs = module_config_texts(session, processing) if processing else {}
            inventory = frozenset(
                session.scalars(
                    select(ArtifactRecord.locator).where(
                        ArtifactRecord.project_version_id == evidence_run.project_version_id,
                        ArtifactRecord.kind == "file",
                    )
                )
            )
            nodes = tuple(
                Stage14Element(
                    "architecture_nodes",
                    n.node_key,
                    n.kind,
                    n.node_digest,
                    attributes=dict(n.attributes),
                    catalog_entity_key=n.catalog_entity_key,
                    locator=n.locator,
                )
                for n in session.scalars(
                    select(ArchitectureNodeRecord)
                    .where(
                        ArchitectureNodeRecord.architecture_run_id == architecture_run_id,
                        ArchitectureNodeRecord.kind.in_(_STAGE14_NODES),
                    )
                    .order_by(ArchitectureNodeRecord.node_key)
                )
            )
            edges = tuple(
                Stage14Element(
                    "architecture_edges",
                    e.edge_key,
                    e.kind,
                    e.edge_digest,
                    e.source_key,
                    e.target_key,
                    e.tier,
                    tuple(e.conditions),
                    dict(e.attributes),
                )
                for e in session.scalars(
                    select(ArchitectureEdgeRecord)
                    .where(
                        ArchitectureEdgeRecord.architecture_run_id == architecture_run_id,
                        ArchitectureEdgeRecord.kind.in_(_STAGE14_EDGES),
                    )
                    .order_by(ArchitectureEdgeRecord.edge_key)
                )
            )
        return FlowInput(
            evidence_run,
            catalog_run_id,
            catalog_digest,
            architecture_run_id,
            architecture_graph_digest,
            inventory,
            {c.locator: c.state for c in coverage_rows},
            tuple(scopes),
            imports,
            exports,
            symbols,
            literals,
            nodes,
            edges,
            tuple(self._evidence.framework_facts(run_id)),
            tuple(self._evidence.module_facts(run_id)),
            configs,
            dict(uncovered),
        )

    # ----------------------------------------------------------------- runs

    def _query(self, project_id: UUID, snapshot_id: UUID) -> Any:
        return select(FlowRunRecord).where(
            FlowRunRecord.project_id == project_id, FlowRunRecord.project_version_id == snapshot_id
        )

    def latest(self, project_id: UUID, snapshot_id: UUID) -> FlowRun | None:
        with self._session_factory() as session:
            r = session.scalar(
                self._query(project_id, snapshot_id)
                .order_by(FlowRunRecord.revision.desc())
                .limit(1)
            )
            return _run(r) if r else None

    def active(self, project_id: UUID, snapshot_id: UUID) -> FlowRun | None:
        with self._session_factory() as session:
            r = session.scalar(
                select(FlowRunRecord)
                .join(
                    ProjectVersionRecord,
                    ProjectVersionRecord.active_flow_run_id == FlowRunRecord.id,
                )
                .where(
                    ProjectVersionRecord.id == snapshot_id,
                    ProjectVersionRecord.project_id == project_id,
                )
            )
            return _run(r) if r else None

    def run(self, project_id: UUID, snapshot_id: UUID, run_id: UUID) -> FlowRun | None:
        with self._session_factory() as session:
            r = session.scalar(
                self._query(project_id, snapshot_id).where(FlowRunRecord.id == run_id)
            )
            return _run(r) if r else None

    def history(
        self, project_id: UUID, snapshot_id: UUID, limit: int, offset: int
    ) -> tuple[list[FlowRun], int]:
        with self._session_factory() as session:
            total = session.scalar(
                select(func.count()).select_from(self._query(project_id, snapshot_id).subquery())
            )
            records = session.scalars(
                self._query(project_id, snapshot_id)
                .order_by(FlowRunRecord.revision.desc())
                .limit(limit)
                .offset(offset)
            ).all()
            return [_run(r) for r in records], int(total or 0)

    def _lock(self, session: Session, run: FlowRun) -> tuple[ProjectVersionRecord, int]:
        version = session.scalar(
            select(ProjectVersionRecord)
            .where(
                ProjectVersionRecord.id == run.project_version_id,
                ProjectVersionRecord.project_id == run.project_id,
            )
            .with_for_update()
        )
        if version is None:
            raise FlowConflictError("Snapshot disappeared before publication.")
        latest = session.scalar(
            select(func.max(FlowRunRecord.revision)).where(
                FlowRunRecord.project_version_id == run.project_version_id
            )
        )
        return version, int(latest or 0)

    @staticmethod
    def _record(run: FlowRun, revision: int, superseded: bool) -> FlowRunRecord:
        return FlowRunRecord(
            id=run.id,
            project_id=run.project_id,
            project_version_id=run.project_version_id,
            revision=revision,
            started_at=run.started_at,
            completed_at=run.completed_at,
            outcome=run.outcome,
            flow_evidence_run_id=run.flow_evidence_run_id,
            evidence_digest=run.evidence_digest,
            catalog_run_id=run.catalog_run_id,
            catalog_digest=run.catalog_digest,
            architecture_run_id=run.architecture_run_id,
            architecture_graph_digest=run.architecture_graph_digest,
            structural_analysis_id=run.structural_analysis_id,
            contract=run.contract,
            contract_digest=digest(run.contract),
            input_authority_digest=run.input_authority_digest,
            graph_digest=run.graph_digest,
            portable_digest=run.portable_digest,
            coverage=run.coverage,
            diagnostics=list(run.diagnostics),
            failure_code=run.failure_code,
            superseded=superseded,
            captured_active_flow_run_id=run.captured_active_run_id,
            captured_latest_revision=run.captured_latest_revision,
        )

    def publish(self, run: FlowRun, build: FlowBuild) -> FlowRun:
        with self._session_factory.begin() as session:
            version, latest = self._lock(session, run)
            if (
                version.active_flow_evidence_run_id != run.flow_evidence_run_id
                or version.active_semantic_catalog_run_id != run.catalog_run_id
                or version.active_architecture_run_id != run.architecture_run_id
                or version.active_analysis_id != run.structural_analysis_id
            ):
                raise FlowConflictError("Flow model input authority changed.")
            superseded = (
                latest != run.captured_latest_revision
                or version.active_flow_run_id != run.captured_active_run_id
            )
            record = self._record(run, latest + 1, superseded)
            session.add(record)
            session.flush()
            self._insert(session, run.id, build)
            if not superseded and run.outcome != "failed":
                version.active_flow_run_id = run.id
            return _run(record)

    def save_failure(self, run: FlowRun, code: str) -> FlowRun:
        with self._session_factory.begin() as session:
            _, latest = self._lock(session, run)
            failed = replace(
                run,
                outcome="failed",
                graph_digest=None,
                portable_digest=None,
                diagnostics=(code,),
                failure_code=code,
            )
            record = self._record(failed, latest + 1, False)
            session.add(record)
            session.flush()
            return _run(record)

    def _insert(self, session: Session, run_id: UUID, build: FlowBuild) -> None:
        node_digests = build.node_digests or {n.key: n.element_digest() for n in build.nodes}
        edge_digests = build.edge_digests or {e.key: e.element_digest() for e in build.edges}
        evidence = [(e.digest, e) for e in build.evidence]
        bulk_insert(
            session,
            FlowEvidenceItemRecord,
            [
                {
                    "flow_run_id": run_id,
                    "digest": key,
                    "kind": e.kind,
                    "refs": list(e.refs),
                    "derived": e.derived,
                }
                for key, e in evidence
            ],
        )
        bulk_insert(
            session,
            FlowNodeRecord,
            [
                {
                    "flow_run_id": run_id,
                    "node_key": n.key,
                    "ordinal": i,
                    "kind": n.kind,
                    "label": n.label,
                    "locator": n.locator,
                    "attributes": n.attributes,
                    "evidence": list(n.evidence),
                    "node_digest": node_digests[n.key],
                }
                for i, n in enumerate(build.nodes)
            ],
        )
        bulk_insert(
            session,
            FlowEdgeRecord,
            [
                {
                    "flow_run_id": run_id,
                    "ordinal": i,
                    "edge_key": e.key,
                    "relation": e.relation,
                    "family": e.family,
                    "source_key": e.source_key,
                    "target_key": e.target_key,
                    "tier": e.tier,
                    "rule": e.rule,
                    "conditions": list(e.conditions),
                    "attributes": e.attributes,
                    "evidence": list(e.evidence),
                    "edge_digest": edge_digests[e.key],
                }
                for i, e in enumerate(build.edges)
            ],
        )
        bulk_insert(
            session,
            FlowDiagnosticRecord,
            [
                {
                    "flow_run_id": run_id,
                    "ordinal": i,
                    "code": d.code,
                    "subject": d.subject,
                    "attributes": d.attributes,
                    "diagnostic_digest": d.digest,
                }
                for i, d in enumerate(build.diagnostics)
            ],
        )
        if build.references is not None:
            _insert_references(session, run_id, build.references)

    # ----------------------------------------------------------------- reads

    def node(self, run_id: UUID, key: str) -> FlowNode | None:
        with self._session_factory() as session:
            r = session.get(FlowNodeRecord, (run_id, key))
            return _node(r) if r else None

    def edges(
        self,
        run_id: UUID,
        *,
        source: str | None = None,
        target: str | None = None,
        relation: str | None = None,
        tier: str | None = None,
        limit: int = 500,
        offset: int = 0,
    ) -> tuple[list[FlowEdge], int]:
        with self._session_factory() as session:
            query = select(FlowEdgeRecord).where(FlowEdgeRecord.flow_run_id == run_id)
            if source is not None:
                query = query.where(FlowEdgeRecord.source_key == source)
            if target is not None:
                query = query.where(FlowEdgeRecord.target_key == target)
            if relation is not None:
                query = query.where(FlowEdgeRecord.relation == relation)
            if tier is not None:
                query = query.where(FlowEdgeRecord.tier == tier)
            total = session.scalar(select(func.count()).select_from(query.subquery()))
            records = session.scalars(
                query.order_by(FlowEdgeRecord.edge_key).limit(limit).offset(offset)
            ).all()
            return [_edge(r) for r in records], int(total or 0)

    def diagnostics(self, run_id: UUID) -> list[FlowDiagnostic]:
        with self._session_factory() as session:
            return [
                FlowDiagnostic(r.code, r.subject, dict(r.attributes))
                for r in session.scalars(
                    select(FlowDiagnosticRecord)
                    .where(FlowDiagnosticRecord.flow_run_id == run_id)
                    .order_by(FlowDiagnosticRecord.ordinal)
                )
            ]

    # ----------------------------------------------------------------- trace inputs (Milestone C)

    def graph(
        self, run_id: UUID, *, budget: Callable[[], float] | None = None
    ) -> tuple[dict[str, FlowNode], list[FlowEdge]]:
        """Every node and edge of a run, for the trace engine's per-run cache."""
        with self._session_factory() as session:
            if budget:
                session.execute(
                    text("SELECT set_config('statement_timeout', :value, true)"),
                    {"value": f"{max(1, int(budget() * 1000))}ms"},
                )
            nodes = {
                r.node_key: _node(r)
                for r in session.scalars(
                    select(FlowNodeRecord)
                    .where(FlowNodeRecord.flow_run_id == run_id)
                    .order_by(FlowNodeRecord.node_key)
                )
            }
            edges = [
                _edge(r)
                for r in session.scalars(
                    select(FlowEdgeRecord)
                    .where(FlowEdgeRecord.flow_run_id == run_id)
                    .order_by(FlowEdgeRecord.edge_key)
                )
            ]
            if budget:
                budget()
        return nodes, edges

    def scopes(
        self, evidence_run_id: UUID, keys: list[tuple[str, str]]
    ) -> dict[tuple[str, str], ScopeInput]:
        """Flow evidence scopes (with callsites and JSX) by (locator, scope key)."""
        wanted = set(keys)
        if not wanted:
            return {}
        found: dict[tuple[str, str], ScopeInput] = {}
        with self._session_factory() as session:
            coverage = {
                c.locator: c
                for c in session.scalars(
                    select(FlowArtifactCoverageRecord).where(
                        FlowArtifactCoverageRecord.flow_evidence_run_id == evidence_run_id,
                        FlowArtifactCoverageRecord.locator.in_({loc for loc, _ in wanted}),
                    )
                )
            }
            for locator, key in sorted(wanted):
                cov = coverage.get(locator)
                if cov is None:
                    continue
                r = session.get(FlowScopeRecord, (evidence_run_id, cov.artifact_analysis_id, key))
                if r is None:
                    continue
                calls = session.scalars(
                    select(FlowCallsiteRecord)
                    .where(
                        FlowCallsiteRecord.flow_evidence_run_id == evidence_run_id,
                        FlowCallsiteRecord.artifact_analysis_id == cov.artifact_analysis_id,
                        FlowCallsiteRecord.scope_key == key,
                    )
                    .order_by(FlowCallsiteRecord.ordinal)
                ).all()
                jsx = session.scalars(
                    select(FlowJsxBindingRecord)
                    .where(
                        FlowJsxBindingRecord.flow_evidence_run_id == evidence_run_id,
                        FlowJsxBindingRecord.artifact_analysis_id == cov.artifact_analysis_id,
                        FlowJsxBindingRecord.scope_key == key,
                    )
                    .order_by(FlowJsxBindingRecord.ordinal)
                ).all()
                found[(locator, key)] = ScopeInput(
                    cov.artifact_analysis_id,
                    locator,
                    cov.language or "",
                    _scope(r, [_callsite(c) for c in calls], [_jsx(j) for j in jsx]),
                )
        return found

    def fingerprints(self, evidence_run_id: UUID, locators: set[str]) -> dict[str, str | None]:
        """Input fingerprints of the artifacts a trace touches (its ``source_digest``)."""
        if not locators:
            return {}
        with self._session_factory() as session:
            return {
                r.locator: r.input_fingerprint
                for r in session.scalars(
                    select(FlowArtifactCoverageRecord).where(
                        FlowArtifactCoverageRecord.flow_evidence_run_id == evidence_run_id,
                        FlowArtifactCoverageRecord.locator.in_(locators),
                    )
                )
            }

    def pin(
        self, run: FlowRun, trace_digest: str, query: dict[str, Any], result: dict[str, Any]
    ) -> None:
        with self._session_factory.begin() as session:
            if session.get(FlowTraceRecord, (run.id, trace_digest)) is None:
                session.add(
                    FlowTraceRecord(
                        flow_run_id=run.id,
                        trace_digest=trace_digest,
                        query=query,
                        result=result,
                        reason="pinned",
                    )
                )

    def pinned(
        self, project_id: UUID, snapshot_id: UUID, trace_digest: str
    ) -> list[tuple[UUID, dict[str, Any], dict[str, Any]]]:
        with self._session_factory() as session:
            rows = session.execute(
                select(FlowTraceRecord.flow_run_id, FlowTraceRecord.query, FlowTraceRecord.result)
                .join(FlowRunRecord, FlowRunRecord.id == FlowTraceRecord.flow_run_id)
                .where(
                    FlowRunRecord.project_id == project_id,
                    FlowRunRecord.project_version_id == snapshot_id,
                    FlowTraceRecord.trace_digest == trace_digest,
                )
                .order_by(FlowRunRecord.revision)
            ).all()
        return [(r[0], dict(r[1]), dict(r[2])) for r in rows]

    # ----------------------------------------------------------------- verification (INV-6)

    def verify(
        self,
        run: FlowRun,
        node_keys: list[str],
        edge_keys: list[str],
        expected: dict[str, str] | None = None,
        *,
        budget: Callable[[], float] | None = None,
    ) -> list[str]:
        """Failures (empty when every element, evidence item and cited row verifies).

        ``expected`` maps element keys to the digests a cached computation used; a stored
        element that differs from them fails (the cache must equal the database)."""
        failures: list[str] = []
        with self._session_factory() as session:
            if budget:
                session.execute(
                    text("SELECT set_config('statement_timeout', :value, true)"),
                    {"value": f"{max(1, int(budget() * 1000))}ms"},
                )
            nodes = (
                session.scalars(
                    select(FlowNodeRecord).where(
                        FlowNodeRecord.flow_run_id == run.id, FlowNodeRecord.node_key.in_(node_keys)
                    )
                ).all()
                if node_keys
                else []
            )
            edges = (
                session.scalars(
                    select(FlowEdgeRecord).where(
                        FlowEdgeRecord.flow_run_id == run.id, FlowEdgeRecord.edge_key.in_(edge_keys)
                    )
                ).all()
                if edge_keys
                else []
            )
            if len(nodes) != len(set(node_keys)) or len(edges) != len(set(edge_keys)):
                failures.append("ELEMENT_MISSING")
            cited: set[str] = set()
            for n in nodes:
                if _node(n).element_digest() != n.node_digest:
                    failures.append(f"NODE_DIGEST_MISMATCH:{n.node_key}")
                if expected and expected.get(n.node_key, n.node_digest) != n.node_digest:
                    failures.append(f"CACHE_DIFFERS:{n.node_key}")
                cited.update(n.evidence)
            for e in edges:
                if _edge(e).element_digest() != e.edge_digest:
                    failures.append(f"EDGE_DIGEST_MISMATCH:{e.edge_key}")
                if expected and expected.get(e.edge_key, e.edge_digest) != e.edge_digest:
                    failures.append(f"CACHE_DIFFERS:{e.edge_key}")
                cited.update(e.evidence)
            failures += self._verify_evidence(session, run, cited, budget=budget)
        return failures

    def _verify_evidence(
        self,
        session: Session,
        run: FlowRun,
        digests: set[str],
        bulk: bool = False,
        *,
        budget: Callable[[], float] | None = None,
    ) -> list[str]:
        """Re-verify evidence items and every row they cite. ``bulk`` (full integrity) preloads
        the cited flow evidence run's rows once instead of one lookup per citation."""
        from buildlens.application.tools import ToolError, active_scope

        admitted = active_scope.get()
        if admitted is not None and (
            admitted.project != run.project_id
            or run.project_version_id not in (admitted.snapshot, *admitted.snapshots)
        ):
            raise ToolError("NESTED_FLOW_PROOF_SCOPE_DENIED", "denied")
        failures: list[str] = []
        if not digests:
            return failures
        # A full integrity check can cite more than PostgreSQL's 65,535 bind parameters.
        # Bound each query while keeping every requested digest in the verification below;
        # batching must never silently truncate the evidence set.
        items: dict[str, FlowEvidenceItemRecord] = {}
        requested = sorted(digests)
        for offset in range(0, len(requested), 1000):
            items.update(
                {
                    r.digest: r
                    for r in session.scalars(
                        select(FlowEvidenceItemRecord).where(
                            FlowEvidenceItemRecord.flow_run_id == run.id,
                            FlowEvidenceItemRecord.digest.in_(requested[offset : offset + 1000]),
                        )
                    )
                }
            )
        sound: dict[str, FlowEvidenceItem] = {}
        for d in requested:
            r = items.get(d)
            if r is None:
                failures.append(f"EVIDENCE_MISSING:{d[:12]}")
                continue
            item = FlowEvidenceItem(r.kind, tuple(r.refs), dict(r.derived))
            if item.digest != d:
                failures.append(f"EVIDENCE_DIGEST_MISMATCH:{d[:12]}")
                continue
            sound[d] = item
        refs = [ref for item in sound.values() for ref in item.refs]
        if admitted is not None:
            refs = [ref for ref in refs if self._own_run(run, ref)]
        owned = self._owned_artifacts(session, run, refs) if admitted is not None else set()
        rows = self._cited_rows(session, refs, bulk=bulk, budget=budget)
        facts: dict[tuple[str, str, str | None], set[tuple[str, str]]] = {}
        for d, item in sound.items():
            if budget:
                budget()
            for ref in item.refs:
                if admitted is not None:
                    if not self._own_run(run, ref):
                        failures.append("CITED_ROW_AUTHORITY_MISMATCH")
                        continue
                    artifact = dict(ref.get("ids") or {}).get("artifact_analysis")
                    if artifact and UUID(str(artifact)) not in owned:
                        failures.append("CITED_ARTIFACT_AUTHORITY_MISMATCH")
                        continue
                if not self._row_verifies(ref, rows, facts):
                    failures.append(f"CITED_ROW_CHANGED:{ref.get('table')}:{d[:12]}")
        return failures

    @staticmethod
    def _own_run(run: FlowRun, ref: dict[str, Any]) -> bool:
        table, ids = ref.get("table"), dict(ref.get("ids") or {})
        expected = (
            run.architecture_run_id
            if table in {"architecture_nodes", "architecture_edges"}
            else run.flow_evidence_run_id
        )
        return table == "import_references" or str(ids.get("run")) == str(expected)

    @staticmethod
    def _owned_artifacts(session: Session, run: FlowRun, refs: list[dict[str, Any]]) -> set[UUID]:
        """Which cited artifact analyses belong to the run's own snapshot and analysis."""
        cited = {
            UUID(str(ids["artifact_analysis"]))
            for ids in (dict(ref.get("ids") or {}) for ref in refs)
            if ids.get("artifact_analysis")
        }
        return {
            identity
            for part in _batches(cited)
            for identity in session.scalars(
                select(ArtifactAnalysisRecord.id).where(
                    ArtifactAnalysisRecord.id.in_(part),
                    ArtifactAnalysisRecord.project_version_id == run.project_version_id,
                    ArtifactAnalysisRecord.structural_analysis_id == run.structural_analysis_id,
                )
            )
        }

    def _cited_rows(
        self,
        session: Session,
        refs: list[dict[str, Any]],
        *,
        bulk: bool,
        budget: Callable[[], float] | None,
    ) -> dict[tuple[Any, ...], str | None]:
        """Digests recomputed from the stored rows ``refs`` cite, read in one statement per table
        (per 1,000 keys) so the cost of a proof does not grow with its citations. A row that is
        absent, or whose own digest no longer matches, has no usable entry."""
        wanted: dict[str, set[tuple[Any, ...]]] = defaultdict(set)
        for ref in refs:
            key = _cited_key(ref)
            if key is not None:
                wanted[key[0]].add(key[1:])
        found: dict[tuple[Any, ...], str | None] = {}

        def parts(table: str) -> Iterator[list[tuple[Any, ...]]]:
            for part in _batches(wanted[table]):
                if budget:
                    budget()
                yield part

        if bulk:
            for evidence_run in {
                key[0]
                for table in ("flow_callsites", "flow_jsx_bindings", "flow_scopes")
                for key in wanted[table]
            }:
                for table, stored in self._preload(session, evidence_run).items():
                    found.update({(table, evidence_run, *k): v for k, v in stored.items()})
        else:
            self._cited_flow_rows(session, parts, found)
        node, edge = ArchitectureNodeRecord, ArchitectureEdgeRecord
        for part in parts("architecture_nodes"):
            for n in session.scalars(
                select(node).where(tuple_(node.architecture_run_id, node.node_key).in_(part))
            ):
                found[("architecture_nodes", n.architecture_run_id, n.node_key)] = n.node_digest
        for part in parts("architecture_edges"):
            for e in session.scalars(
                select(edge).where(tuple_(edge.architecture_run_id, edge.edge_key).in_(part))
            ):
                found[("architecture_edges", e.architecture_run_id, e.edge_key)] = e.edge_digest
        row = ImportReferenceRecord
        for part in parts("import_references"):
            for i, locator in session.execute(
                select(row, ArtifactAnalysisRecord.locator)
                .join(ArtifactAnalysisRecord, ArtifactAnalysisRecord.id == row.artifact_analysis_id)
                .where(
                    tuple_(row.artifact_analysis_id, row.statement_ordinal, row.item_ordinal).in_(
                        part
                    )
                )
            ):
                key = (i.artifact_analysis_id, i.statement_ordinal, i.item_ordinal)
                found[("import_references", *key)] = ImportInput(
                    i.artifact_analysis_id,
                    locator,
                    i.owner_symbol_id,
                    i.form,
                    i.from_module,
                    i.name,
                    i.alias,
                    i.level,
                    i.statement_ordinal,
                    i.item_ordinal,
                ).row_digest
        return found

    @staticmethod
    def _cited_flow_rows(
        session: Session,
        parts: Callable[[str], Iterator[list[tuple[Any, ...]]]],
        found: dict[tuple[Any, ...], str | None],
    ) -> None:
        call, jsx, scope = FlowCallsiteRecord, FlowJsxBindingRecord, FlowScopeRecord
        for part in parts("flow_callsites"):
            for c in session.scalars(
                select(call).where(
                    tuple_(
                        call.flow_evidence_run_id,
                        call.artifact_analysis_id,
                        call.scope_key,
                        call.ordinal,
                    ).in_(part)
                )
            ):
                key = (c.flow_evidence_run_id, c.artifact_analysis_id, c.scope_key, c.ordinal)
                found[("flow_callsites", *key)] = callsite_digest(_callsite(c))
        for part in parts("flow_jsx_bindings"):
            for j in session.scalars(
                select(jsx).where(
                    tuple_(
                        jsx.flow_evidence_run_id,
                        jsx.artifact_analysis_id,
                        jsx.scope_key,
                        jsx.ordinal,
                    ).in_(part)
                )
            ):
                key = (j.flow_evidence_run_id, j.artifact_analysis_id, j.scope_key, j.ordinal)
                found[("flow_jsx_bindings", *key)] = jsx_digest(_jsx(j))
        for part in parts("flow_scopes"):
            calls: dict[tuple[Any, ...], list[FlowCallsite]] = defaultdict(list)
            bindings: dict[tuple[Any, ...], list[FlowJsxBinding]] = defaultdict(list)
            for c in session.scalars(
                select(call)
                .where(
                    tuple_(
                        call.flow_evidence_run_id, call.artifact_analysis_id, call.scope_key
                    ).in_(part)
                )
                .order_by(call.ordinal)
            ):
                owner = (c.flow_evidence_run_id, c.artifact_analysis_id, c.scope_key)
                calls[owner].append(_callsite(c))
            for j in session.scalars(
                select(jsx)
                .where(
                    tuple_(jsx.flow_evidence_run_id, jsx.artifact_analysis_id, jsx.scope_key).in_(
                        part
                    )
                )
                .order_by(jsx.ordinal)
            ):
                owner = (j.flow_evidence_run_id, j.artifact_analysis_id, j.scope_key)
                bindings[owner].append(_jsx(j))
            for s in session.scalars(
                select(scope).where(
                    tuple_(
                        scope.flow_evidence_run_id, scope.artifact_analysis_id, scope.scope_key
                    ).in_(part)
                )
            ):
                owner = (s.flow_evidence_run_id, s.artifact_analysis_id, s.scope_key)
                computed = _scope(s, calls.get(owner, []), bindings.get(owner, [])).digest
                found[("flow_scopes", *owner)] = computed if computed == s.scope_digest else None

    @staticmethod
    def _preload(session: Session, evidence_run_id: UUID) -> dict[str, dict[Any, Any]]:
        """Digests of one evidence run's callsites, JSX bindings and (recomputed) scopes."""
        calls: dict[tuple[UUID, str], list[FlowCallsite]] = defaultdict(list)
        sites: dict[Any, str] = {}
        for c in session.scalars(
            select(FlowCallsiteRecord)
            .where(FlowCallsiteRecord.flow_evidence_run_id == evidence_run_id)
            .order_by(FlowCallsiteRecord.ordinal)
        ):
            value = _callsite(c)
            calls[(c.artifact_analysis_id, c.scope_key)].append(value)
            sites[(c.artifact_analysis_id, c.scope_key, c.ordinal)] = callsite_digest(value)
        bindings: dict[tuple[UUID, str], list[FlowJsxBinding]] = defaultdict(list)
        jsx: dict[Any, str] = {}
        for j in session.scalars(
            select(FlowJsxBindingRecord)
            .where(FlowJsxBindingRecord.flow_evidence_run_id == evidence_run_id)
            .order_by(FlowJsxBindingRecord.ordinal)
        ):
            value_j = _jsx(j)
            bindings[(j.artifact_analysis_id, j.scope_key)].append(value_j)
            jsx[(j.artifact_analysis_id, j.scope_key, j.ordinal)] = jsx_digest(value_j)
        scopes: dict[Any, str | None] = {}
        for r in session.scalars(
            select(FlowScopeRecord).where(FlowScopeRecord.flow_evidence_run_id == evidence_run_id)
        ):
            owner = (r.artifact_analysis_id, r.scope_key)
            computed = _scope(r, calls.get(owner, []), bindings.get(owner, [])).digest
            scopes[owner] = computed if computed == r.scope_digest else None
        return {"flow_callsites": sites, "flow_jsx_bindings": jsx, "flow_scopes": scopes}

    def _row_verifies(
        self,
        ref: dict[str, Any],
        rows: dict[tuple[Any, ...], str | None],
        facts: dict[tuple[str, str, str | None], set[tuple[str, str]]],
    ) -> bool:
        table, ids, expected = ref.get("table"), dict(ref.get("ids") or {}), ref.get("row_digest")
        key = _cited_key(ref)
        if key is not None:
            digest_now = rows.get(key)
            return digest_now is not None and digest_now == expected
        if table not in {"flow_framework_facts", "flow_module_facts"}:
            return False
        from buildlens.application.tools import active_scope

        run_id = UUID(ids["run"])
        locator = str(ids["locator"]) if active_scope.get() is not None else None
        group = (str(table), str(run_id), locator)
        if group not in facts:
            stored: Iterable[Any] = (
                self._evidence.framework_facts(run_id, locator)
                if table == "flow_framework_facts"
                else self._evidence.module_facts(run_id, locator)
            )
            facts[group] = {(f.locator, fact_row_digest(f)) for f in stored}
        return (ids["locator"], expected) in facts[group]

    def integrity(self, run: FlowRun) -> dict[str, Any]:
        """Full, non-authoritative inspection: every element, every evidence item, the graph digest."""  # noqa: E501
        with self._session_factory() as session:
            node_rows = session.scalars(
                select(FlowNodeRecord).where(FlowNodeRecord.flow_run_id == run.id)
            ).all()
            edge_rows = session.scalars(
                select(FlowEdgeRecord).where(FlowEdgeRecord.flow_run_id == run.id)
            ).all()
            nodes = [_node(r) for r in node_rows]
            edges = [_edge(r) for r in edge_rows]
            stored_nodes = {r.node_key: r.node_digest for r in node_rows}
            stored_edges = {r.edge_key: r.edge_digest for r in edge_rows}
            items = {
                r.digest: FlowEvidenceItem(r.kind, tuple(r.refs), dict(r.derived))
                for r in session.scalars(
                    select(FlowEvidenceItemRecord).where(
                        FlowEvidenceItemRecord.flow_run_id == run.id
                    )
                )
            }
            failures = [
                f"NODE_DIGEST_MISMATCH:{n.key}"
                for n in nodes
                if n.element_digest() != stored_nodes[n.key]
            ]
            failures += [
                f"EDGE_DIGEST_MISMATCH:{e.key}"
                for e in edges
                if e.element_digest() != stored_edges[e.key]
            ]
            failures += self._verify_evidence(
                session,
                run,
                set(items)
                | {d for n in nodes for d in n.evidence}
                | {d for e in edges for d in e.evidence},
                bulk=True,
            )
            diagnostics = [
                FlowDiagnostic(r.code, r.subject, dict(r.attributes))
                for r in session.scalars(
                    select(FlowDiagnosticRecord).where(FlowDiagnosticRecord.flow_run_id == run.id)
                )
            ]
        if (
            not failures
            and graph_digest_of(
                tuple(nodes),
                tuple(edges),
                tuple(diagnostics),
                items,
                version=str(run.contract.get("flow_model") or FLOW_MODEL_VERSION),
            )
            != run.graph_digest
        ):
            failures.append("GRAPH_DIGEST_MISMATCH")
        with self._session_factory() as session:
            index = session.get(FlowReferenceIndexRecord, run.id)
        if index is not None and not failures:
            by_key = {n.key: n for n in nodes}
            edges.sort(key=lambda e: e.key)
            rebuilt = project_references(
                run.graph_digest or "", by_key, edges, unresolved_uses(by_key, edges)
            )
            if rebuilt.contract == index.contract and rebuilt.digest != index.index_digest:
                failures.append("REFERENCE_INDEX_MISMATCH")
        return {
            "nodes": len(nodes),
            "edges": len(edges),
            "evidence": len(items),
            "failures": failures[:200],
            "failure_count": len(failures),
            "verified": not failures,
        }


__all__ = ["FlowIntegrityError", "SqlAlchemyFlowStore"]
