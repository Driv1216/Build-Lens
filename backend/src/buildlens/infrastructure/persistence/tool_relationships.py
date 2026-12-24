"""Indexed planning projections of published architecture, flow and structural rows."""

from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import and_, or_, select, text
from sqlalchemy.orm import Session, sessionmaker

from buildlens.application.architecture import StoredGraph
from buildlens.application.tools import Scope, ToolError, Work
from buildlens.domain.architecture import (
    ArchitectureEdge,
    ArchitectureNode,
    ArchitectureRun,
    architecture_contract,
    edge_digest,
    node_digest,
)
from buildlens.domain.flow import FlowEdge, FlowNode, FlowRun, flow_model_contract
from buildlens.domain.flow_evidence import flow_evidence_contract
from buildlens.domain.semantic import catalog_contract
from buildlens.domain.source import digest, processing_contract, structural_contract
from buildlens.domain.tools import Json, SymbolArgs
from buildlens.infrastructure.persistence.architecture import SqlAlchemyArchitectureStore
from buildlens.infrastructure.persistence.architecture import _run as architecture_run
from buildlens.infrastructure.persistence.flow import SqlAlchemyFlowStore, _edge, _node
from buildlens.infrastructure.persistence.flow import _run as flow_run
from buildlens.infrastructure.persistence.models import (
    ArchitectureDiagnosticRecord,
    ArchitectureDiagnosticSubjectRecord,
    ArchitectureEdgeRecord,
    ArchitectureNodeRecord,
    ArchitectureRunRecord,
    ArtifactAnalysisRecord,
    FlowEdgeRecord,
    FlowEvidenceRunRecord,
    FlowNodeRecord,
    FlowRunRecord,
    ProcessingRunRecord,
    ProjectVersionRecord,
    SemanticCatalogRunRecord,
    StructuralAnalysisRecord,
    SymbolRecord,
)
from buildlens.infrastructure.persistence.structural import _current_declarations


def bounded(session: Session, work: Work) -> None:
    session.execute(
        text("SELECT set_config('statement_timeout', :value, true)"),
        {"value": f"{max(1, int(work.remaining() * 1000))}ms"},
    )


class IndexedRelationships:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions
        self.architecture = SqlAlchemyArchitectureStore(sessions)
        self.flow = SqlAlchemyFlowStore(sessions)

    def authority(self, scope: Scope, work: Work) -> Json:
        from buildlens.infrastructure.persistence.tool_inventory import current_authority

        with self.sessions() as session:
            bounded(session, work)
            return current_authority(session, scope)

    def graph_authority(self, scope: Scope, kind: str, work: Work) -> ArchitectureRun | FlowRun:
        """A strict bounded subset: identical active structural inputs, compatible
        producer headers, and subsequently verified referenced rows. No claim of
        whole-run freshness or integrity is inferred from these header checks.
        Equivalent-but-reanalyzed inputs require the legacy explicit native read.
        """
        with self.sessions() as session:
            bounded(session, work)
            version = ProjectVersionRecord
            # One joined read: this runs for every tool call, and each statement is charged.
            headers = session.execute(
                select(
                    version,
                    StructuralAnalysisRecord,
                    ProcessingRunRecord,
                    SemanticCatalogRunRecord,
                    ArchitectureRunRecord,
                    FlowEvidenceRunRecord,
                    FlowRunRecord,
                )
                .outerjoin(
                    StructuralAnalysisRecord,
                    StructuralAnalysisRecord.id == version.active_analysis_id,
                )
                .outerjoin(
                    ProcessingRunRecord, ProcessingRunRecord.id == version.active_processing_run_id
                )
                .outerjoin(
                    SemanticCatalogRunRecord,
                    SemanticCatalogRunRecord.id == version.active_semantic_catalog_run_id,
                )
                .outerjoin(
                    ArchitectureRunRecord,
                    ArchitectureRunRecord.id == version.active_architecture_run_id,
                )
                .outerjoin(
                    FlowEvidenceRunRecord,
                    FlowEvidenceRunRecord.id == version.active_flow_evidence_run_id,
                )
                .outerjoin(FlowRunRecord, FlowRunRecord.id == version.active_flow_run_id)
                .where(
                    version.id == scope.snapshot,
                    version.project_id == scope.project,
                    version.scan_completed_at.is_not(None),
                )
            ).one_or_none()
            if headers is None:
                raise ToolError("SNAPSHOT_NOT_FOUND")
            _, s, p, c, a, e, f = headers
            if any(row is None for row in (s, p, c, a)):
                raise ToolError("SCOPED_GRAPH_AUTHORITY_UNAVAILABLE")
            assert s is not None and p is not None and c is not None and a is not None
            if (
                any(
                    row.project_version_id != scope.snapshot
                    or row.outcome == "failed"
                    or row.quarantined
                    or row.superseded
                    for row in (s, p, c, a)
                )
                or c.project_id != scope.project
                or a.project_id != scope.project
                or s.producer_contract != structural_contract()
                or p.processing_contract != processing_contract()
                or p.structural_analysis_id != s.id
                or c.structural_analysis_id != s.id
                or c.structural_revision != s.revision
                or c.processing_run_id != p.id
                or c.processing_revision != p.revision
                or c.processing_contract != p.processing_contract
                or c.catalog_contract != catalog_contract()
                or a.catalog_run_id != c.id
                or a.catalog_digest != c.catalog_digest
                or a.structural_analysis_id != s.id
                or a.structural_revision != s.revision
                or a.architecture_contract != architecture_contract()
                or not a.graph_digest
            ):
                raise ToolError("SCOPED_GRAPH_HEADER_CONTRACT_OR_INPUT_CHANGED", "conflict")
            if kind == "architecture":
                return architecture_run(a)
            if e is None or f is None:
                raise ToolError("SCOPED_FLOW_AUTHORITY_UNAVAILABLE")
            if (
                any(
                    row.project_id != scope.project
                    or row.project_version_id != scope.snapshot
                    or row.outcome == "failed"
                    or row.superseded
                    for row in (e, f)
                )
                or e.structural_analysis_id != s.id
                or e.structural_revision != s.revision
                or e.contract != flow_evidence_contract()
                or e.contract_digest != digest(e.contract)
                or f.flow_evidence_run_id != e.id
                or f.evidence_digest != e.evidence_digest
                or f.catalog_run_id != c.id
                or f.catalog_digest != c.catalog_digest
                or f.architecture_run_id != a.id
                or f.architecture_graph_digest != a.graph_digest
                or f.structural_analysis_id != s.id
                or f.contract != flow_model_contract()
                or not f.graph_digest
            ):
                raise ToolError("SCOPED_FLOW_HEADER_CONTRACT_OR_INPUT_CHANGED", "conflict")
            return flow_run(f)

    def symbols(self, scope: Scope, args: SymbolArgs, work: Work) -> tuple[str, list[Json]]:
        with self.sessions() as session:
            bounded(session, work)
            analysis = session.scalar(
                select(ProjectVersionRecord.active_analysis_id).where(
                    ProjectVersionRecord.id == scope.snapshot,
                    ProjectVersionRecord.project_id == scope.project,
                )
            )
            if analysis is None:
                raise ToolError("STRUCTURAL_AUTHORITY_UNAVAILABLE")
            query = (
                select(SymbolRecord, ArtifactAnalysisRecord.locator)
                .join(
                    ArtifactAnalysisRecord,
                    ArtifactAnalysisRecord.id == SymbolRecord.artifact_analysis_id,
                )
                .where(
                    SymbolRecord.structural_analysis_id == analysis,
                    _current_declarations(),
                    (
                        or_(
                            SymbolRecord.name == args.name, SymbolRecord.qualified_name == args.name
                        )
                        if args.exact
                        else SymbolRecord.name.icontains(args.name, autoescape=True)
                    ),
                )
            )
            if args.kind:
                query = query.where(SymbolRecord.kind == args.kind)
            if args.prefix:
                query = query.where(
                    or_(
                        ArtifactAnalysisRecord.locator == args.prefix,
                        ArtifactAnalysisRecord.locator.startswith(
                            args.prefix + "/", autoescape=True
                        ),
                    )
                )
            if args.after:
                try:
                    locator, symbol = args.after.rsplit("|", 1)
                    after = UUID(symbol)
                except ValueError:
                    raise ToolError("INVALID_SYMBOL_CURSOR", "invalid") from None
                query = query.where(
                    (ArtifactAnalysisRecord.locator > locator)
                    | ((ArtifactAnalysisRecord.locator == locator) & (SymbolRecord.id > after))
                )
            records = session.execute(
                query.order_by(ArtifactAnalysisRecord.locator, SymbolRecord.id).limit(
                    args.limit + 1
                )
            ).all()
            return str(analysis), [
                {
                    "id": str(row.id),
                    "name": row.name,
                    "qualified_name": row.qualified_name,
                    "kind": row.kind,
                    "locator": locator,
                    "line": row.start_line,
                    "end_line": row.end_line,
                    "digest": row.state_fingerprint,
                }
                for row, locator in records
            ]

    def architecture_page(
        self,
        run: ArchitectureRun,
        key: str,
        direction: str,
        kinds: Iterable[str],
        limit: int,
        work: Work,
        after: int = -1,
    ) -> tuple[list[ArchitectureNode], list[ArchitectureEdge], bool, int]:
        column = (
            ArchitectureEdgeRecord.source_key
            if direction == "out"
            else ArchitectureEdgeRecord.target_key
        )
        work.charge(graph_pages=1, candidate_edges=limit + 1)
        with self.sessions() as session:
            bounded(session, work)
            rows = list(
                session.scalars(
                    select(ArchitectureEdgeRecord)
                    .where(
                        ArchitectureEdgeRecord.architecture_run_id == run.id,
                        column == key,
                        ArchitectureEdgeRecord.ordinal > after,
                        ArchitectureEdgeRecord.kind.in_(tuple(kinds)),
                    )
                    .order_by(ArchitectureEdgeRecord.ordinal)
                    .limit(limit + 1)
                )
            )
            keys = {key}
            for item in rows[:limit]:
                keys.add(item.source_key)
                if item.target_key:
                    keys.add(item.target_key)
            ancestors_incomplete = self._add_ancestors(session, run.id, keys, work)
            diagnostic = ArchitectureDiagnosticRecord
            subject = ArchitectureDiagnosticSubjectRecord
            opaque = (
                session.scalar(
                    select(diagnostic.ordinal)
                    .join(
                        subject,
                        and_(
                            subject.architecture_run_id == diagnostic.architecture_run_id,
                            subject.diagnostic_ordinal == diagnostic.ordinal,
                        ),
                    )
                    .where(
                        diagnostic.architecture_run_id == run.id,
                        diagnostic.code == "DYNAMIC_IMPORT_OPAQUE",
                        subject.node_key.in_(keys),
                    )
                    .limit(1)
                )
                is not None
            )
            graph = self.architecture._graph(
                session,
                run.id,
                nodes=sorted(keys),
                edges=[row.ordinal for row in rows[:limit]],
            )
        self._verify_architecture(run, graph, keys, min(len(rows), limit))
        work.remaining()
        return (
            list(graph.nodes),
            list(graph.edges),
            (len(rows) > limit or ancestors_incomplete or opaque),
            rows[min(len(rows), limit) - 1].ordinal if len(rows) > limit else -1,
        )

    @staticmethod
    def _add_ancestors(session: Session, run: UUID, keys: set[str], work: Work) -> bool:
        frontier = set(keys)
        for _ in range(8):
            work.remaining()
            parents = {
                parent
                for parent in session.scalars(
                    select(ArchitectureNodeRecord.parent_key).where(
                        ArchitectureNodeRecord.architecture_run_id == run,
                        ArchitectureNodeRecord.node_key.in_(frontier),
                    )
                )
                if parent
            }
            frontier = parents - keys
            if not frontier:
                return False
            if len(keys) + len(frontier) > 250:
                return True
            keys.update(frontier)
        return True

    def _verify_architecture(
        self,
        run: ArchitectureRun,
        graph: StoredGraph,
        keys: set[str],
        count: int,
    ) -> None:
        if {node.key for node in graph.nodes} != keys or len(graph.edges) != count:
            raise ToolError("ARCHITECTURE_SCOPE_INCOMPLETE")
        if any(
            node_digest(node) != expected
            for node, expected in zip(graph.nodes, graph.node_digests, strict=True)
        ) or any(
            edge_digest(edge) != expected
            for edge, expected in zip(graph.edges, graph.edge_digests, strict=True)
        ):
            raise ToolError("ARCHITECTURE_INTEGRITY_FAILED", "integrity_failed")
        links = {link for node in graph.nodes for link in node.evidence}
        links.update(link for edge in graph.edges for link in edge.evidence)
        if len(links) > 500:
            raise ToolError("ARCHITECTURE_VERIFICATION_BUDGET")
        statuses = self.architecture.verify_evidence(run, list(links))
        if any(statuses.get(link) != "verified" for link in links):
            raise ToolError("ARCHITECTURE_INTEGRITY_FAILED", "integrity_failed")

    def verify_architecture_edges(
        self, run: ArchitectureRun, expected: dict[str, str], work: Work
    ) -> None:
        with self.sessions() as session:
            bounded(session, work)
            rows = list(
                session.scalars(
                    select(ArchitectureEdgeRecord).where(
                        ArchitectureEdgeRecord.architecture_run_id == run.id,
                        ArchitectureEdgeRecord.edge_key.in_(expected),
                    )
                )
            )
            if {row.edge_key: row.edge_digest for row in rows} != expected:
                raise ToolError("ARCHITECTURE_EVIDENCE_CHANGED", "integrity_failed")
            keys = {row.source_key for row in rows}
            keys.update(row.target_key for row in rows if row.target_key)
            graph = self.architecture._graph(
                session,
                run.id,
                nodes=sorted(keys),
                edges=[row.ordinal for row in rows],
            )
        self._verify_architecture(run, graph, keys, len(expected))
        work.remaining()

    def verify_flow_edges(self, run: FlowRun, expected: dict[str, str], work: Work) -> None:
        with self.sessions() as session:
            bounded(session, work)
            rows = list(
                session.scalars(
                    select(FlowEdgeRecord).where(
                        FlowEdgeRecord.flow_run_id == run.id,
                        FlowEdgeRecord.edge_key.in_(expected),
                    )
                )
            )
            if {row.edge_key: row.edge_digest for row in rows} != expected:
                raise ToolError("FLOW_EVIDENCE_CHANGED", "integrity_failed")
            keys = {row.source_key for row in rows}
            keys.update(row.target_key for row in rows if row.target_key)
        if self.flow.verify(run, sorted(keys), list(expected), expected, budget=work.remaining):
            raise ToolError("FLOW_EVIDENCE_CHANGED", "integrity_failed")
        work.remaining()

    def flow_page(
        self,
        run: FlowRun,
        key: str,
        direction: str,
        limit: int,
        work: Work,
        after: int = -1,
        relations: tuple[str, ...] = (),
    ) -> tuple[list[FlowNode], list[FlowEdge], bool, int]:
        work.charge(graph_pages=1, candidate_edges=limit + 1)
        column = FlowEdgeRecord.source_key if direction == "out" else FlowEdgeRecord.target_key
        with self.sessions() as session:
            bounded(session, work)
            rows = list(
                session.scalars(
                    select(FlowEdgeRecord)
                    .where(
                        FlowEdgeRecord.flow_run_id == run.id,
                        column == key,
                        FlowEdgeRecord.ordinal > after,
                        *([FlowEdgeRecord.relation.in_(relations)] if relations else []),
                    )
                    .order_by(FlowEdgeRecord.ordinal)
                    .limit(limit + 1)
                )
            )
            keys = {key}
            for item in rows[:limit]:
                keys.add(item.source_key)
                if item.target_key:
                    keys.add(item.target_key)
            nodes = list(
                session.scalars(
                    select(FlowNodeRecord).where(
                        FlowNodeRecord.flow_run_id == run.id,
                        FlowNodeRecord.node_key.in_(keys),
                    )
                )
            )
            if {row.node_key for row in nodes} != keys:
                raise ToolError("FLOW_SCOPE_INCOMPLETE")
            edges = [_edge(row) for row in rows[:limit]]
            domain_nodes = [_node(row) for row in nodes]
            expected = {node.key: node.element_digest() for node in domain_nodes}
            expected.update({edge.key: edge.element_digest() for edge in edges})
        failures = self.flow.verify(
            run,
            sorted(keys),
            [edge.key for edge in edges],
            expected,
            budget=work.remaining,
        )
        if failures:
            raise ToolError("FLOW_INTEGRITY_FAILED", "integrity_failed")
        work.remaining()
        return (
            domain_nodes,
            edges,
            len(rows) > limit,
            rows[limit - 1].ordinal if len(rows) > limit else -1,
        )

    def trace_fits(self, run: UUID, work: Work) -> bool:
        with self.sessions() as session:
            bounded(session, work)
            edges = session.execute(
                select(FlowEdgeRecord.ordinal).where(FlowEdgeRecord.flow_run_id == run).limit(20001)
            ).fetchmany(20001)
            nodes = session.execute(
                select(FlowNodeRecord.ordinal).where(FlowNodeRecord.flow_run_id == run).limit(20001)
            ).fetchmany(20001)
            return len(edges) <= 20000 and len(nodes) <= 20000

    def anchors(self, kind: str, run: UUID, locator: str, limit: int, work: Work) -> list[str]:
        with self.sessions() as session:
            bounded(session, work)
            if kind == "flow":
                query = (
                    select(FlowNodeRecord.node_key)
                    .where(
                        FlowNodeRecord.flow_run_id == run,
                        FlowNodeRecord.locator == locator,
                        FlowNodeRecord.kind.in_(
                            ("function", "scope", "api_endpoint", "http_request")
                        ),
                    )
                    .order_by(FlowNodeRecord.node_key)
                )
            else:
                query = (
                    select(ArchitectureNodeRecord.node_key)
                    .where(
                        ArchitectureNodeRecord.architecture_run_id == run,
                        ArchitectureNodeRecord.locator == locator,
                    )
                    .order_by(ArchitectureNodeRecord.node_key)
                )
            return list(session.scalars(query.limit(min(limit, 12) + 1)))
