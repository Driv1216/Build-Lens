"""Adapters to the existing analytical application services."""

from collections.abc import Callable
from typing import Protocol, cast
from uuid import UUID

from buildlens.application.architecture import ArchitectureService
from buildlens.application.architecture_rules import ArchitectureRulesService, RulesNotFoundError
from buildlens.application.context import ContextService
from buildlens.application.flow import FlowService
from buildlens.application.flow_trace_service import FlowTraceService
from buildlens.application.impact import (
    AnalysisRequest,
    Deadline,
    ImpactError,
    ImpactService,
    PrepareRequest,
    SnapshotSelection,
)
from buildlens.application.retrieval import RetrievalService
from buildlens.application.semantic_catalog import SemanticCatalogService
from buildlens.application.tool_sources import safe_locator
from buildlens.application.tools import Observation, Scope, ToolError, Work, authorized_sides
from buildlens.domain.architecture import (
    MODULE_EDGE_KINDS,
    ArchitectureEdge,
    ArchitectureNode,
    ArchitectureRun,
    edge_digest,
    node_digest,
)
from buildlens.domain.architecture_rules import Rule, glob_expression, rules_digest
from buildlens.domain.flow import FlowEdge, FlowNode, FlowRun
from buildlens.domain.flow_trace import TraceQuery
from buildlens.domain.retrieval import RetrievalFilters
from buildlens.domain.source import digest
from buildlens.domain.tools import (
    ArchitectureArgs,
    CatalogResult,
    EntityArgs,
    Evidence,
    FlowArgs,
    GraphCursor,
    ImpactArgs,
    ImpactResult,
    ItemPage,
    Json,
    Relationships,
    RetrieveArgs,
    SymbolArgs,
)


class RelationshipReads(Protocol):
    def graph_authority(self, scope: Scope, kind: str, work: Work) -> ArchitectureRun | FlowRun: ...
    def authority(self, scope: Scope, work: Work) -> Json: ...
    def symbols(self, scope: Scope, args: SymbolArgs, work: Work) -> tuple[str, list[Json]]: ...
    def architecture_page(
        self,
        run: ArchitectureRun,
        key: str,
        direction: str,
        kinds: tuple[str, ...],
        limit: int,
        work: Work,
        after: int = -1,
    ) -> tuple[list[ArchitectureNode], list[ArchitectureEdge], bool, int]: ...
    def flow_page(
        self,
        run: FlowRun,
        key: str,
        direction: str,
        limit: int,
        work: Work,
        after: int = -1,
        relations: tuple[str, ...] = (),
    ) -> tuple[list[FlowNode], list[FlowEdge], bool, int]: ...
    def trace_fits(self, run: UUID, work: Work) -> bool: ...
    def verify_architecture_edges(
        self, run: ArchitectureRun, expected: dict[str, str], work: Work
    ) -> None: ...
    def verify_flow_edges(self, run: FlowRun, expected: dict[str, str], work: Work) -> None: ...
    def anchors(self, kind: str, run: UUID, locator: str, limit: int, work: Work) -> list[str]: ...


def dependencies(**values: object) -> Json:
    return {
        "dependencies": {
            key: str(value) if value is not None else None for key, value in values.items()
        }
    }


def _bounded_keys(
    initial: list[str],
    depth: int,
    direction: str,
    read: Callable[[str, str, int], tuple[list[Json], list[Json], bool]],
) -> tuple[list[Json], list[Json], list[str], list[str]]:
    nodes: dict[str, Json] = {}
    edges: dict[str, Json] = {}
    queue = [(key, 1) for key in sorted(set(initial))]
    visited = set(initial)
    frontier: set[str] = set()
    missing: set[str] = set()
    directions = ("out", "in") if direction == "both" else (direction,)
    for key, level in queue:
        for side in directions:
            if len(edges) >= 200:
                frontier.add(key)
                continue
            try:
                ns, es, more = read(key, side, 200 - len(edges))
            except ToolError as error:
                if error.outcome in {"cancelled", "integrity_failed"}:
                    raise
                missing.add(error.code)
                frontier.add(key)
                continue
            nodes.update((str(node["key"]), node) for node in ns)
            edges.update((str(edge["key"]), edge) for edge in es)
            if more:
                frontier.add(key)
            if level < depth:
                for node in sorted(
                    str(node["key"])
                    for node in ns
                    if node["kind"] not in {"container", "workspace"}
                ):
                    if node not in visited:
                        if len(visited) >= 36:
                            frontier.add(node)
                        else:
                            visited.add(node)
                            queue.append((node, level + 1))
    return list(nodes.values()), list(edges.values()), sorted(frontier), sorted(missing)


class IntelligenceTools:
    def __init__(
        self,
        store: RelationshipReads,
        retrieval: RetrievalService,
        context: ContextService,
        catalog: SemanticCatalogService,
        architecture: ArchitectureService,
        rules: ArchitectureRulesService,
        flow: FlowService,
        traces: FlowTraceService,
        impact: ImpactService,
    ) -> None:
        self.store, self.retrieval, self.context = store, retrieval, context
        self.catalog, self.architecture, self.rules = catalog, architecture, rules
        self.flow, self.traces, self.impact = flow, traces, impact

    def symbols(self, scope: Scope, args: SymbolArgs, work: Work) -> Observation:
        if args.prefix:
            safe_locator(args.prefix)
        run, items = self.store.symbols(scope, args, work)
        page = items[: args.limit]
        more = len(items) > args.limit
        authority = dependencies(structure=run)
        evidence = [
            Evidence(
                kind="declaration",
                key=str(row["id"]),
                locator=str(row["locator"]),
                line=cast(int, row["line"]),
                digest=cast(str | None, row["digest"]),
                authority={"structure": run},
                replay="recompute",
            )
            for row in page
        ]
        return Observation(
            ItemPage(items=page, next=f"{page[-1]['locator']}|{page[-1]['id']}" if more else None),
            authority,
            evidence,
            ["SYMBOL_PAGE_LIMIT"] if more else [],
        )

    def retrieve(self, scope: Scope, args: RetrieveArgs, work: Work) -> Observation:
        filters = RetrievalFilters(safe_locator(args.locator) if args.locator else None)
        gaps: list[str] = []
        if args.ranking == "local_cross_encoder":
            context = self.context.build(
                scope.project,
                scope.snapshot,
                args.query,
                args.mode,
                args.ranking,
                filters,
                parent_deadline=work.expires,
            )
            self.context.verify_result(context, deadline=work.expires)
            rows = [
                (item.chunk, item.rerank_rank, item.retrieval.rank if item.retrieval else None)
                for item in context.items[: args.limit]
            ]
            processing, embedding = context.processing_run, context.embedding_run
            if context.reranker_state != "completed":
                gaps.append(f"RERANKER_{context.reranker_state.upper()}")
            if context.retrieval.candidates_truncated or len(context.items) > args.limit:
                gaps.append("RETRIEVAL_WINDOW")
        else:
            result = self.retrieval.search(
                scope.project,
                scope.snapshot,
                args.mode,
                args.query,
                args.limit,
                filters,
                deadline=work.expires,
            )
            rows = [(hit.chunk, None, hit.rank) for hit in result.hits]
            processing, embedding = result.processing_run, result.embedding_run
            if result.final_candidate_cap_truncated or len(rows) == args.limit:
                gaps.append("RETRIEVAL_WINDOW")
        authority = dependencies(processing=processing.id)
        if embedding:
            cast(Json, authority["dependencies"])["embeddings"] = str(embedding.id)
        items: list[Json] = []
        evidence = []
        for chunk, rank, retrieval_rank in rows:
            snippet = chunk.content
            items.append(
                {
                    "id": str(chunk.id),
                    "locator": chunk.locator,
                    "line": chunk.span.start_line,
                    "end_line": chunk.span.end_line,
                    "digest": chunk.content_hash,
                    "rank": rank,
                    "retrieval_rank": retrieval_rank,
                    "text": snippet,
                    "symbol": str(chunk.symbol_id) if chunk.symbol_id else None,
                }
            )
            evidence.append(
                Evidence(
                    kind="chunk",
                    key=str(chunk.id),
                    digest=chunk.content_hash,
                    locator=chunk.locator,
                    line=chunk.span.start_line,
                    authority={"processing": str(processing.id)},
                    replay="native",
                )
            )
        return Observation(ItemPage(items=items), authority, evidence, gaps)

    def entity(
        self, scope: Scope, args: EntityArgs, work: Work, *, run_id: UUID | None = None
    ) -> Observation:
        if args.after is not None and (args.direction == "both" or args.catalog is None):
            raise ToolError("CATALOG_CURSOR_REQUIRES_DIRECTION_AND_RUN", "invalid")
        detail = self.catalog.entity(
            scope.project,
            scope.snapshot,
            args.key,
            run_id or args.catalog,
            relation_limit=args.limit + 1,
            relation_after=args.after,
        )
        work.remaining()
        if detail.integrity_errors:
            raise ToolError("CATALOG_INTEGRITY_FAILED", "integrity_failed")
        authority = dependencies(catalog=detail.run.id)
        facts: list[Json] = [
            {
                "id": fact.fact_digest,
                "kind": fact.fact_kind,
                "text": fact.rendered_text,
                "verification": fact.verification,
                "producer": fact.renderer_version,
            }
            for fact in detail.facts
            if fact.verification == "verified"
        ]
        pages = {}
        if args.direction in {"out", "both"}:
            pages["out"] = detail.outgoing
        if args.direction in {"in", "both"}:
            pages["in"] = detail.incoming
        cursors = {
            side: page[args.limit - 1].ordinal
            for side, page in pages.items()
            if len(page) > args.limit
        }
        relations: list[Json] = [
            {
                "direction": side,
                "ordinal": edge.ordinal,
                "kind": edge.kind,
                "source": edge.source_entity_key,
                "target": edge.target_entity_key,
                "basis": edge.fact_digest,
                "status": edge.resolution_status,
            }
            for side, page in pages.items()
            for edge in page[: args.limit]
        ]
        return Observation(
            CatalogResult(
                entity={
                    "key": args.key,
                    "kind": detail.entity.kind,
                    "locator": detail.entity.locator,
                    "name": detail.entity.name,
                },
                facts=facts,
                relationships=relations,
                cursors=cursors,
            ),
            authority,
            [
                Evidence(
                    kind="catalog_fact",
                    key=str(fact["id"]),
                    digest=str(fact["id"]),
                    locator=detail.entity.locator,
                    observation=str(fact["text"]),
                    authority={"catalog": str(detail.run.id), "entity": args.key},
                )
                for fact in facts
            ],
            ["CATALOG_RELATION_LIMIT"] if cursors else [],
        )

    def query_architecture(
        self, scope: Scope, args: ArchitectureArgs, work: Work, *, run_id: UUID | None = None
    ) -> Observation:
        if work.ledger is not None and run_id is None:
            run = cast(ArchitectureRun, self.store.graph_authority(scope, "architecture", work))
        else:
            run, _ = self.architecture.select(scope.project, scope.snapshot, run_id)
        kinds = (
            tuple(MODULE_EDGE_KINDS)
            if args.view != "api"
            else (
                "calls_endpoint",
                "declares_endpoint",
                "contains",
                "mounts",
                "invokes_transport",
            )
        )
        if args.relations:
            if not set(args.relations).issubset(kinds):
                raise ToolError("ARCHITECTURE_RELATION_NOT_ADMITTED", "invalid")
            kinds = tuple(sorted(set(args.relations)))
        cursor_scope = digest(
            [str(scope.project), str(scope.snapshot), args.view, kinds, args.rule_version]
        )
        self._cursor(args, run.id, cursor_scope)
        continuations: list[GraphCursor] = []
        keys = []
        omitted_anchors = []
        for key in args.keys:
            if key.startswith("locator:"):
                locator = safe_locator(key.removeprefix("locator:"))
                matches = self.store.anchors("architecture", run.id, locator, args.limit, work)
                anchor_limit = min(args.limit, 12)
                if len(matches) > anchor_limit or not matches:
                    omitted_anchors.append(key)
                keys.extend(matches[:anchor_limit])
                if args.view != "api":
                    keys.append("module:" + locator)
            else:
                keys.append(key)

        def read(key: str, side: str, budget: int) -> tuple[list[Json], list[Json], bool]:
            ns, es, more, after = self.store.architecture_page(
                run,
                key,
                side,
                kinds,
                min(args.limit, budget),
                work,
                args.cursor.after if args.cursor else -1,
            )
            if after >= 0:
                continuations.append(
                    GraphCursor(
                        producer=run.id,
                        selector_digest=cursor_scope,
                        node=key,
                        direction=side,
                        after=after,
                    )
                )
            return (
                [
                    {
                        "key": node.key,
                        "kind": node.kind,
                        "locator": node.locator,
                        "name": node.name,
                        "coverage": node.coverage_state,
                        "literals": node.attributes.get("literals"),
                        "parent": node.parent_key,
                        "entity": node.catalog_entity_key,
                        "digest": node_digest(node),
                    }
                    for node in ns
                ],
                [
                    {
                        "key": edge.key,
                        "source": edge.source_key,
                        "target": edge.target_key,
                        "kind": edge.kind,
                        "tier": edge.tier,
                        "import_class": edge.import_class,
                        "status": edge.resolution_status,
                        "digest": edge_digest(edge),
                        "conditions": list(edge.conditions),
                        "basis": [link.digest for link in edge.evidence],
                    }
                    for edge in es
                ],
                more,
            )

        keys = list(dict.fromkeys(keys))
        nodes, edges, frontier, gaps = _bounded_keys(keys[:12], args.depth, args.direction, read)
        frontier.extend(omitted_anchors)
        if len(keys) > 12:
            frontier.extend(keys[12:36])
        if work.ledger is not None:
            gaps.append("SCOPED_HEADERS_AND_REFERENCED_PROOFS_ONLY")
        if not nodes:
            gaps.append("ARCHITECTURE_ANCHOR_UNAVAILABLE")
        if (
            frontier
            or run.outcome != "complete"
            or any(edge["tier"] == "unknown" for edge in edges)
        ):
            gaps.append("ARCHITECTURE_SCOPE_PARTIAL")
        authority = dependencies(architecture=run.id, catalog=run.catalog_run_id)
        authority["graph_digest"] = run.graph_digest
        rules: list[Json] = []
        if args.view == "rules":
            try:
                rule_set = self.rules.rule_set(scope.project, args.rule_version)
            except RulesNotFoundError:
                gaps.append("ARCHITECTURE_RULES_UNAVAILABLE")
                if args.rule_version is None:
                    cast(Json, authority["dependencies"])["rules"] = None
            else:
                if rules_digest(rule_set.rules) != rule_set.digest:
                    raise ToolError("ARCHITECTURE_RULES_INTEGRITY_FAILED", "integrity_failed")
                if args.rule_version is None:
                    cast(Json, authority["dependencies"])["rules"] = rule_set.version
                authority["rule_set"] = str(rule_set.id)
                authority["rule_digest"] = rule_set.digest
                rules = [
                    _rule_result(rule, nodes, edges, gaps, rule_set.version)
                    for rule in rule_set.rules
                ]
        evidence = [
            Evidence(
                kind="architecture_edge",
                key=str(edge["key"]),
                digest=str(edge["digest"]),
                authority={"architecture": str(run.id), "graph": run.graph_digest},
                observation=(
                    f"Architecture {edge['kind']} from {edge['source']} "
                    f"to {edge['target']} ({edge['tier']})."
                ),
            )
            for edge in edges
        ]
        return Observation(
            Relationships(
                nodes=nodes,
                relationships=edges,
                rules=rules,
                frontier=frontier,
                continuations=continuations,
            ),
            authority,
            evidence,
            gaps,
        )

    def trace_flow(
        self, scope: Scope, args: FlowArgs, work: Work, *, run_id: UUID | None = None
    ) -> Observation:
        if work.ledger is not None and run_id is None:
            run = cast(FlowRun, self.store.graph_authority(scope, "flow", work))
        else:
            run, _ = self.flow.select(scope.project, scope.snapshot, run_id)
        authority = dependencies(
            flow=run.id,
            flow_evidence=run.flow_evidence_run_id,
            architecture=run.architecture_run_id,
            catalog=run.catalog_run_id,
        )
        authority["graph_digest"] = run.graph_digest
        authority["producer"] = run.contract
        if args.view == "trace":
            if work.ledger is not None:
                raise ToolError("FULL_TRACE_METERING_UNAVAILABLE_USE_INDEXED_WITNESSES")
            if len(args.keys) != 1 or args.direction == "both":
                raise ToolError("EXPLICIT_TRACE_ENTRY_AND_DIRECTION_REQUIRED", "invalid")
            if not self.store.trace_fits(run.id, work):
                raise ToolError("GRAPH_BUDGET_EXCEEDED")
            report = self.traces.trace(
                scope.project,
                scope.snapshot,
                run.id,
                TraceQuery(
                    entry=args.keys[0],
                    direction="forward" if args.direction == "out" else "backward",
                    max_depth=args.depth,
                    max_hops=40,
                    fanout=args.limit,
                ),
                budget=work.remaining,
            )
            work.remaining()
            return Observation(
                Relationships(nodes=[], relationships=[], trace=report),
                authority,
                [
                    Evidence(
                        kind="flow_trace",
                        key=report["trace_digest"],
                        digest=report["trace_digest"],
                        replay="recompute",
                    )
                ],
                ["FLOW_TRACE_PARTIAL"] if report["status"] != "complete" else [],
            )
        if args.depth > 2:
            raise ToolError("FLOW_RELATIONSHIP_DEPTH_LIMIT", "invalid")
        cursor_scope = digest(
            [str(scope.project), str(scope.snapshot), args.view, sorted(args.relations)]
        )
        self._cursor(args, run.id, cursor_scope)
        continuations: list[GraphCursor] = []
        keys = []
        omitted_anchors = []
        for key in args.keys:
            if key.startswith("locator:"):
                locator = safe_locator(key.removeprefix("locator:"))
                matches = self.store.anchors("flow", run.id, locator, args.limit, work)
                anchor_limit = min(args.limit, 12)
                if len(matches) > anchor_limit or not matches:
                    omitted_anchors.append(key)
                keys.extend(matches[:anchor_limit])
            else:
                keys.append(key)

        def read(key: str, side: str, budget: int) -> tuple[list[Json], list[Json], bool]:
            ns, es, more, after = self.store.flow_page(
                run,
                key,
                side,
                min(args.limit, budget),
                work,
                args.cursor.after if args.cursor else -1,
                tuple(args.relations),
            )
            if after >= 0:
                continuations.append(
                    GraphCursor(
                        producer=run.id,
                        selector_digest=cursor_scope,
                        node=key,
                        direction=side,
                        after=after,
                    )
                )
            return (
                [
                    {
                        "key": node.key,
                        "kind": node.kind,
                        "locator": node.locator,
                        "label": node.label,
                        "digest": node.element_digest(),
                    }
                    for node in ns
                ],
                [
                    {
                        "key": edge.key,
                        "source": edge.source_key,
                        "target": edge.target_key,
                        "kind": edge.relation,
                        "tier": edge.tier,
                        "digest": edge.element_digest(),
                        "conditions": list(edge.conditions),
                        "basis": list(edge.evidence),
                    }
                    for edge in es
                ],
                more,
            )

        keys = list(dict.fromkeys(keys))
        nodes, edges, frontier, gaps = _bounded_keys(keys[:12], args.depth, args.direction, read)
        frontier.extend(omitted_anchors)
        if len(keys) > 12:
            frontier.extend(keys[12:36])
        if work.ledger is not None:
            gaps.append("SCOPED_HEADERS_AND_REFERENCED_PROOFS_ONLY")
        if not nodes:
            gaps.append("FLOW_ANCHOR_UNAVAILABLE")
        if frontier or run.outcome != "complete":
            gaps.append("FLOW_SCOPE_PARTIAL")
        if any(edge["kind"] == "calls_endpoint" for edge in edges):
            gaps.append("HTTP_LINK_INDEPENDENT_EVALUATION_PENDING")
        return Observation(
            Relationships(
                nodes=nodes, relationships=edges, frontier=frontier, continuations=continuations
            ),
            authority,
            [
                Evidence(
                    kind="flow_edge",
                    key=str(edge["key"]),
                    digest=str(edge["digest"]),
                    observation=(
                        f"Flow {edge['kind']} from {edge['source']} "
                        f"to {edge['target']} ({edge['tier']})."
                    ),
                    authority={"flow": str(run.id), "graph": run.graph_digest},
                )
                for edge in edges
            ],
            [*gaps, "RELATIONSHIPS_WITHOUT_EXECUTION_VERDICTS"],
        )

    @staticmethod
    def _cursor(args: ArchitectureArgs | FlowArgs, producer: UUID, selector: str) -> None:
        cursor = args.cursor
        if cursor is not None and (
            cursor.producer != producer
            or cursor.selector_digest != selector
            or args.keys != [cursor.node]
            or args.direction != cursor.direction
            or args.depth != 1
        ):
            raise ToolError("GRAPH_CURSOR_SCOPE_CHANGED", "conflict")

    def analyze(self, scope: Scope, args: ImpactArgs, work: Work) -> Observation:
        try:
            native = Deadline(work.remaining(), work.cancelled)
            if args.mode == "snapshots":
                if not args.baseline or not args.locators or args.baseline == scope.snapshot:
                    raise ToolError("EXPLICIT_SNAPSHOT_PAIR_AND_LOCATORS_REQUIRED", "invalid")
                selected = (
                    scope.narrow(args.baseline)
                    if scope.caller == "investigator"
                    else Scope(scope.project, args.baseline, scope.caller)
                )
                captured = {
                    str(scope.snapshot): self.store.authority(scope, work),
                    str(args.baseline): self.store.authority(selected, work),
                }
                with authorized_sides(scope, captured):
                    report = self.impact.analyze(
                        scope.project,
                        AnalysisRequest(
                            mode="snapshots",
                            before=SnapshotSelection(snapshot_id=args.baseline),
                            after=SnapshotSelection(snapshot_id=scope.snapshot),
                            locators=args.locators,
                            save=False,
                        ),
                        native,
                    )
                result = self.impact_projection(report, None)
                # Dependencies on the old side are separately qualified, not primary pointers.
                result.authority.pop("dependencies", None)
                result.authority["snapshot_dependencies"] = captured
                return result
            if args.mode == "entity" and args.entity and not args.report:
                report = self.impact.analyze(
                    scope.project,
                    AnalysisRequest(
                        mode="entity",
                        before=SnapshotSelection(snapshot_id=scope.snapshot),
                        entity=args.entity,
                    ),
                    native,
                )
                return self.impact_projection(report, None)
            if args.mode == "retained" and args.report and not args.entity:
                report = self.impact.show(scope.project, args.report, deadline=native)
                if report["authority"]["old"]["snapshot_id"] != str(scope.snapshot):
                    raise ToolError("IMPACT_REPORT_NOT_FOUND")
                captured = {}
                report_authority = cast(Json, report["authority"])
                for side in ("old", "new"):
                    side_authority = report_authority.get(side)
                    if not isinstance(side_authority, dict) or not side_authority.get(
                        "snapshot_id"
                    ):
                        continue
                    snapshot = UUID(str(side_authority["snapshot_id"]))
                    selected = (
                        scope.narrow(snapshot)
                        if scope.caller == "investigator"
                        else Scope(scope.project, snapshot, scope.caller)
                    )
                    captured[str(snapshot)] = self.store.authority(selected, work)
                with authorized_sides(scope, captured):
                    verification = self.impact.show(
                        scope.project,
                        args.report,
                        verify=True,
                        deadline=native,
                    )
                result = self.impact_projection(report, verification)
                result.authority["snapshot_dependencies"] = captured
                return result
            raise ToolError("CONFIRMED_PLAN_HYPOTHESIS_REQUIRED", "denied")
        except ImpactError as error:
            raise self.impact_error(error) from None

    def hypothesis(
        self, scope: Scope, request: AnalysisRequest, prepare: bool, work: Work
    ) -> Observation:
        if (
            scope.caller != "plan"
            or request.mode != "hypothesis"
            or request.before.snapshot_id != (scope.snapshot)
        ):
            raise ToolError("CONFIRMED_PLAN_HYPOTHESIS_REQUIRED", "denied")
        deadline = Deadline(work.remaining(), work.cancelled)
        try:
            if prepare:
                self.impact.prepare(
                    scope.project,
                    PrepareRequest(
                        selection=request.before,
                        locators=request.locators,
                        seal_flow=False,
                    ),
                    deadline,
                )
            report = self.impact.analyze(scope.project, request, deadline)
            if not report["retained"]:
                raise ToolError("IMPACT_REPORT_RETENTION_UNAVAILABLE")
            verification = self.impact.show(
                scope.project,
                report["result_digest"],
                verify=True,
                deadline=deadline,
            )
            return self.impact_projection(report, verification)
        except ImpactError as error:
            raise self.impact_error(error) from None

    def verify_relationships(self, scope: Scope, evidence: list[Json], work: Work) -> None:
        groups: dict[tuple[str, str], list[Json]] = {}
        for item in evidence:
            kind = str(item["kind"])
            if kind not in {"architecture_edge", "flow_edge", "catalog_fact"}:
                continue
            authority = cast(Json, item["authority"])
            key = {
                "architecture_edge": "architecture",
                "flow_edge": "flow",
                "catalog_fact": "catalog",
            }[kind]
            groups.setdefault((kind, str(authority[key])), []).append(item)
        for (kind, run_id), members in groups.items():
            work.remaining()
            expected = {str(item["key"]): str(item["digest"]) for item in members}
            if kind == "architecture_edge":
                arch = self.architecture.run(scope.project, scope.snapshot, UUID(run_id))
                if arch.quarantined or any(
                    cast(Json, item["authority"]).get("graph") != arch.graph_digest
                    for item in members
                ):
                    raise ToolError("ARCHITECTURE_EVIDENCE_CHANGED", "integrity_failed")
                self.store.verify_architecture_edges(arch, expected, work)
            elif kind == "flow_edge":
                flow = self.flow.run(scope.project, scope.snapshot, UUID(run_id))
                if any(
                    cast(Json, item["authority"]).get("graph") != flow.graph_digest
                    for item in members
                ):
                    raise ToolError("FLOW_EVIDENCE_CHANGED", "integrity_failed")
                self.store.verify_flow_edges(flow, expected, work)
            else:
                by_entity: dict[str, set[str]] = {}
                for item in members:
                    authority = cast(Json, item["authority"])
                    by_entity.setdefault(str(authority["entity"]), set()).add(str(item["key"]))
                for entity, facts in by_entity.items():
                    work.remaining()
                    detail = self.catalog.entity(
                        scope.project,
                        scope.snapshot,
                        entity,
                        UUID(run_id),
                        relation_limit=1,
                    )
                    verified = {
                        fact.fact_digest for fact in detail.facts if fact.verification == "verified"
                    }
                    if detail.integrity_errors or not facts <= verified:
                        raise ToolError("CATALOG_EVIDENCE_CHANGED", "integrity_failed")

    def verify_consumed_projections(
        self, scope: Scope, analysis: list[Json], work: Work
    ) -> set[str]:
        gaps = set()
        for projection in analysis:
            name = projection["tool"]
            if name not in {"query_architecture", "trace_flow", "inspect_entity"}:
                continue
            query = projection.get("query")
            authority = projection.get("authority")
            if not isinstance(query, dict) or not isinstance(authority, dict):
                gaps.add("NATIVE_PROJECTION_REPLAY_UNAVAILABLE")
                continue
            work.remaining()
            dependencies_ = cast(Json, authority["dependencies"])
            if name == "query_architecture":
                args = ArchitectureArgs.model_validate(query)
                rules = cast(list[Json], projection.get("rules", []))
                if rules:
                    args = args.model_copy(update={"rule_version": rules[0]["version"]})
                elif args.view == "rules":
                    gaps.add("RULE_SET_REPLAY_UNAVAILABLE")
                    continue
                replay = self.query_architecture(
                    scope, args, work, run_id=UUID(str(dependencies_["architecture"]))
                )
                matches = replay.authority.get("rule_digest") == authority.get("rule_digest")
                fields = ("nodes", "relationships", "rules", "frontier")
            elif name == "trace_flow":
                args_flow = FlowArgs.model_validate(query)
                if args_flow.view == "trace":
                    gaps.add("UNPINNED_TRACE_REQUIRES_RECOMPUTATION")
                    continue
                replay = self.trace_flow(
                    scope, args_flow, work, run_id=UUID(str(dependencies_["flow"]))
                )
                matches = True
                fields = ("nodes", "relationships", "rules", "frontier")
            else:
                replay = self.entity(
                    scope,
                    EntityArgs.model_validate(query),
                    work,
                    run_id=UUID(str(dependencies_["catalog"])),
                )
                matches = True
                fields = ("entity", "relationships", "facts", "cursors")
            payload = replay.data.model_dump(mode="json")
            if not matches or any(payload[field] != projection.get(field) for field in fields):
                raise ToolError("PLAN_NATIVE_PROJECTION_CHANGED", "integrity_failed")
        return gaps

    @staticmethod
    def impact_error(error: ImpactError) -> ToolError:
        if "INTEGRITY" in error.code:
            return ToolError(error.code, "integrity_failed")
        if "DEADLINE" in error.code or "TIMEOUT" in error.code:
            return ToolError(error.code, "timeout")
        if "CANCEL" in error.code:
            return ToolError(error.code, "cancelled")
        if "BUSY" in error.code:
            return ToolError(error.code, "busy")
        return ToolError(error.code)

    @staticmethod
    def impact_projection(report: Json, verification: Json | None) -> Observation:
        native = cast(Json, cast(Json, report["authority"])["old"])
        authority: Json = {
            "native": report["authority"],
            "producer": report["syntax_contract"],
            "impact_contract": report["contract"],
        }
        if verification is None or verification.get("freshness") == "current":
            authority["dependencies"] = {
                key: native[f"{key if key != 'structure' else 'structural'}_id"]
                for key in ("flow", "catalog", "architecture", "structure")
                if native.get(f"{key if key != 'structure' else 'structural'}_id")
            }
        report_id = str(report["result_digest"])
        payload = ImpactResult(
            mode=str(report["mode"]),
            status=str(report["status"]),
            report_digest=report_id,
            candidate_digest=cast(str | None, report.get("candidate_digest")),
            changes=cast(list[Json], report["changes"])[:50],
            findings=cast(list[Json], report["findings"])[:50],
            tests=cast(list[Json], report["tests"])[:30],
            verification_gaps=cast(list[Json], report["verification_gaps"])[:30],
            verification=verification,
            frontier=cast(list[Json], report.get("frontier", []))[:40],
            preparations=cast(list[Json], report.get("preparations", []))[:20],
            comparisons=cast(list[Json], report.get("comparisons", []))[:30],
        )
        gaps = list(cast(list[str], report["gaps"]))
        if verification:
            gaps.extend(cast(list[str], verification.get("reasons", [])))
        if (
            len(payload.changes) < len(cast(list[Json], report["changes"]))
            or len(payload.findings) < len(cast(list[Json], report["findings"]))
            or len(payload.tests) < len(cast(list[Json], report["tests"]))
            or len(payload.verification_gaps) < len(cast(list[Json], report["verification_gaps"]))
            or len(payload.frontier) < len(cast(list[Json], report.get("frontier", [])))
            or len(payload.preparations) < len(cast(list[Json], report.get("preparations", [])))
            or len(payload.comparisons) < len(cast(list[Json], report.get("comparisons", [])))
        ):
            gaps.append("IMPACT_PROJECTION_TRUNCATED")
        return Observation(
            payload,
            authority,
            [
                Evidence(
                    kind="impact_report",
                    key=report_id,
                    digest=report_id,
                    authority={"snapshot": native["snapshot_id"], "contract": report["contract"]},
                    replay="native" if verification else "recompute",
                )
            ],
            gaps,
        )


def _rule_result(
    rule: Rule, nodes: list[Json], edges: list[Json], gaps: list[str], version: int
) -> Json:
    all_nodes = {str(node["key"]): node for node in nodes}

    def matched(selectors: tuple[str, ...], node: Json) -> bool | None:
        locator = str(node.get("locator") or "")
        ancestry = {str(node["key"])}
        parent = node.get("parent")
        while isinstance(parent, str) and parent not in ancestry:
            ancestor = all_nodes.get(parent)
            if ancestor is None:
                break
            ancestry.add(parent)
            parent = ancestor.get("parent")

        def flag(selector: str) -> bool | None:
            if selector.startswith("module:"):
                return selector == str(node["key"])
            if selector.startswith(("workspace:", "container:")):
                return True if selector in ancestry else None if parent else False
            return bool(glob_expression(selector).match(locator))

        flags = [flag(selector) for selector in selectors]
        return True if True in flags else None if None in flags else False

    by_key = {key: node for key, node in all_nodes.items() if node["kind"] == "module"}
    violations = []
    applicable = 0
    groups = (rule.sources, rule.targets) if rule.kind == "forbid" else rule.layers
    unknown = any(
        not any(matched(group, node) is True for node in by_key.values()) for group in groups
    )
    source_groups = (rule.sources,) if rule.kind == "forbid" else rule.layers
    unknown |= any(
        (
            node.get("coverage") not in {"analysed", "not_code"}
            or node.get("literals") in {"not_extracted", "failed", "not_current"}
        )
        and any(matched(group, node) is True for group in source_groups)
        for node in by_key.values()
    )
    for edge in edges:
        source = by_key.get(str(edge["source"]))
        target = by_key.get(str(edge["target"]))
        if edge["import_class"] not in rule.classes:
            unknown |= (
                edge["import_class"] == "presumed_unconditional"
                and "unconditional" in rule.classes
                and source is not None
                and any(matched(group, source) is True for group in source_groups)
            )
            continue
        if not source or not target or edge["tier"] == "unknown":
            unknown = True
            continue
        if rule.kind == "forbid":
            left, right = matched(rule.sources, source), matched(rule.targets, target)
            unknown |= left is None or right is None
            applicable += int(left is True)
            violation = left is True and right is True
        else:
            left_layers = [matched(group, source) for group in rule.layers]
            right_layers = [matched(group, target) for group in rule.layers]
            if None in left_layers + right_layers:
                unknown = True
                continue
            from_layers = [i for i, yes in enumerate(left_layers) if yes]
            to_layers = [i for i, yes in enumerate(right_layers) if yes]
            unknown |= len(from_layers) > 1 or len(to_layers) > 1
            applicable += int(len(from_layers) == len(to_layers) == 1)
            violation = len(from_layers) == len(to_layers) == 1 and from_layers[0] > to_layers[0]
        if violation:
            violations.append(str(edge["key"]))
    status = "undetermined"
    if violations:
        status = "supported_violation"
    elif applicable and not gaps and not unknown:
        status = "supported_satisfaction"
    return {
        "name": rule.name,
        "version": version,
        "rule": rule.as_json(),
        "status": status,
        "witnesses": violations,
        "matched_edges": applicable,
        "scope": "selected_edges",
        "coverage_gaps": gaps,
        "reason": "SELECTOR_OR_EDGE_UNDETERMINED" if unknown else "GLOBAL_MEMBERSHIP_NOT_CHECKED",
        "digest": digest(rule.as_json()),
    }
