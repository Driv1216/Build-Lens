"""Reviewed PostgreSQL reference graph for retention.v1. Unknown edges disable maintenance."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import Connection, text

from buildlens.domain.source import digest


class RetentionError(Exception):
    """A safe refusal, without source data."""


# Only these exclusively owned relations may be removed with a verified graph.
CHILDREN = {
    "flow_symbol_references": "reference_digest",
    "flow_reference_indexes": "index_digest",
    "flow_nodes": "node_digest",
    "flow_edges": "edge_digest",
    "flow_diagnostics": "diagnostic_digest",
    "flow_evidence_items": "digest",
}
CACHE = "embedding_vector_cache"
WORKERS = "background_workers"
LEDGER = {"retention_plans", "retention_tombstones"}
# Upstream facts cannot cite a derived flow model, cache entry or worker. Their concrete
# references (including the active pointer) are still checked against the live FK graph.
UPSTREAM = set(
    """
    alembic_version projects project_versions artifacts artifact_identities
    artifact_analyses artifact_extractions structural_analyses architecture_literals
    symbol_identities symbols symbol_facts symbol_references import_references export_references
    processing_runs artifact_processings chunks chunk_lexical_documents
    embedding_runs chunk_embeddings
    semantic_catalog_runs semantic_entities semantic_facts semantic_relations
    architecture_component_members architecture_components architecture_diagnostic_subjects
    architecture_diagnostics architecture_edges architecture_evidence architecture_evidence_links
    architecture_nodes architecture_rule_sets architecture_runs
    flow_artifact_coverage flow_callsites flow_display_texts flow_evidence_runs
    flow_framework_facts flow_jsx_bindings flow_module_facts flow_scopes job_classes
""".split()
)
# Scan all fields of every possible downstream consumer, including native keys, arrays,
# request and result envelopes, job worker_id, trace anchors, manifests and nested JSON.
SOFT = set(
    """
    background_jobs background_job_dependencies background_job_events
    build_agent_returns build_candidate_facts build_events build_runs build_verification_events
    build_verification_receipts build_verifications chat_turns chats
    claim_assessments claim_evidence_links claim_exceptions claim_relations engineering_claims
    engineering_plan_approvals engineering_plan_revisions engineering_plans
    evaluation_archives evaluation_experiments evaluation_media_groups evaluation_members
    evaluation_reviews evaluation_revisions evaluation_trials
    external_approvals external_attempts external_audit_events external_catalog_entries
    external_ci_profiles external_connections external_observations external_previews
    external_reconciliations external_requests failure_findings failure_incidents
    failure_regressions
    flow_explanation_attempts flow_explanation_claims flow_explanation_items
    flow_explanation_outcomes flow_explanation_plans flow_explanation_runs flow_trace_records
    impact_flow_seal_shards impact_flow_seals impact_preparations impact_reports
    investigation_diagnostics investigation_events investigation_leases investigation_previews
    investigations knowledge_dependencies knowledge_generation_attempts
    knowledge_projection_progress knowledge_references learning_explanations learning_manifests
    media_blobs media_events media_extractions media_interpretations media_regions
    media_relationships media_revisions memory_entries memory_relations memory_revisions
    memory_search_entries model_attestations model_catalog_revisions native_policy_decisions
    native_tool_receipts native_traces observability_attempts observability_exports
    observability_feedback review_audit_events review_declarations review_exceptions
    review_findings review_history review_matches review_paths review_policies
    review_publications review_requests review_runs routing_decisions routing_evidence
    routing_policies routing_usage runtime_decisions runtime_effects runtime_events
    runtime_intents runtime_workflows semantic_claims semantic_generation_attempt_outcomes
    semantic_generation_attempts semantic_generation_late_receipts semantic_generation_plan_items
    semantic_generation_plans semantic_generation_runs semantic_index_entries
    semantic_interpretations skill_audit_events skill_dependencies skill_import_chunks
    skill_import_sessions skill_packages skill_requests skill_run_steps skill_runs
    skill_trust_events skill_versions strategy_approvals strategy_authority_state
    trace_anchors trace_pins visual_coverage visual_findings visual_measurements
    visual_observations visual_references
""".split()
)
TABLES = UPSTREAM | SOFT | LEDGER | set(CHILDREN) | {CACHE, WORKERS, "flow_runs"}


@dataclass(frozen=True, order=True)
class Edge:
    source: str
    target: str
    fields: tuple[str, ...]
    keys: tuple[str, ...]
    action: str

    def join(self, left: str, right: str) -> str:
        return " AND ".join(
            f'{left}."{a}" = {right}."{b}"' for a, b in zip(self.fields, self.keys, strict=True)
        )


@dataclass(frozen=True)
class Graph:
    columns: dict[str, list[str]]
    edges: list[Edge]

    def owner(self, table: str) -> tuple[str, str]:
        """Follow non-null owner links for rows without a direct project_id."""
        queue = [(table, "t", "")]
        seen: set[str] = set()
        while queue:
            name, alias, joins = queue.pop(0)
            if name in seen:
                continue
            seen.add(name)
            if name == "projects":
                return f"{alias}.id", joins
            if "project_id" in self.columns[name]:
                return f"{alias}.project_id", joins
            for edge in self.edges:
                if edge.source == name and edge.target not in seen:
                    parent = f"p{len(seen)}"
                    join = f' LEFT JOIN "{edge.target}" {parent} ON {edge.join(alias, parent)}'
                    queue.append((edge.target, parent, joins + join))
        return "NULL::uuid", ""


def classify(db: Connection) -> Graph:
    rows = db.execute(
        text("""
        SELECT c.relname, array_agg(a.attname ORDER BY a.attnum)
        FROM pg_class c JOIN pg_namespace n ON c.relnamespace=n.oid
        JOIN pg_attribute a ON a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped
        WHERE c.relkind IN ('r','p','f','m') AND n.nspname='public'
        AND NOT c.relrowsecurity AND NOT c.relhassubclass AND NOT c.relhasrules
        GROUP BY c.relname
    """)
    )
    columns = {name: fields for name, fields in rows}
    if TABLES != columns.keys():
        raise RetentionError(f"UNCLASSIFIED_TABLE: {sorted(TABLES ^ columns.keys())}")
    rows = db.execute(
        text("""
        SELECT s.relname, t.relname,
          ARRAY(SELECT a.attname FROM unnest(k.conkey) WITH ORDINALITY u(num,i)
            JOIN pg_attribute a ON a.attrelid=s.oid AND a.attnum=u.num ORDER BY i),
          ARRAY(SELECT a.attname FROM unnest(k.confkey) WITH ORDINALITY u(num,i)
            JOIN pg_attribute a ON a.attrelid=t.oid AND a.attnum=u.num ORDER BY i),
          k.confdeltype
        FROM pg_constraint k JOIN pg_class s ON s.oid=k.conrelid
          JOIN pg_class t ON t.oid=k.confrelid
        WHERE k.contype='f' AND ('public'::regnamespace IN (s.relnamespace,t.relnamespace))
    """)
    )
    edges = sorted(Edge(s, t, tuple(a), tuple(b), act) for s, t, a, b, act in rows)
    signature = digest([columns, [[e.source, e.target, e.fields, e.keys, e.action] for e in edges]])
    if signature != "4ca278ee4f8152b27ae048b04238f0dad621167da2f84a93168ca43b522ab965":
        raise RetentionError(f"UNCLASSIFIED_SCHEMA: {signature}")
    if db.scalar(
        text("""
        SELECT EXISTS (SELECT FROM pg_trigger g JOIN pg_class c ON g.tgrelid=c.oid
          WHERE c.relnamespace='public'::regnamespace AND NOT g.tgisinternal
          AND c.relname = ANY(:tables))
    """),
        {"tables": [*CHILDREN, "flow_runs", CACHE, WORKERS]},
    ):
        raise RetentionError("UNCLASSIFIED_TRIGGER")
    return Graph(columns, edges)
