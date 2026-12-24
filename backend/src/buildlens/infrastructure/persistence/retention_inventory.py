"""Read-only accounting, reference discovery and verification for one retention snapshot."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, text
from sqlalchemy.orm import sessionmaker

from buildlens.application.flow_trace import unresolved_uses
from buildlens.domain.flow import FLOW_MODEL_VERSION, FlowEvidenceItem, graph_digest_of
from buildlens.domain.flow_references import SymbolReference, project_references
from buildlens.domain.source import digest
from buildlens.infrastructure.persistence.flow import SqlAlchemyFlowStore
from buildlens.infrastructure.persistence.retention_graph import (
    CACHE,
    CHILDREN,
    LEDGER,
    SOFT,
    TABLES,
    WORKERS,
    Graph,
    RetentionError,
)

Record = dict[str, Any]
References = dict[str, set[str]]
RUNS = {
    "structural_analyses",
    "processing_runs",
    "embedding_runs",
    "semantic_catalog_runs",
    "semantic_generation_runs",
    "architecture_runs",
    "flow_evidence_runs",
    "flow_runs",
}
# A graph is an indivisible unit. One reviewed plan commits at most this many rows.
MAX_ROWS = 500_000
MAX_ITEMS = 1000


def inventory(db: Connection, graph: Graph) -> tuple[list[Record], str]:
    counts = []
    state = {}
    for name in sorted(TABLES):
        owner, joins = graph.owner(name)
        rows = db.execute(
            text(f"""
            SELECT {owner} AS owner, count(*), sum(pg_column_size(t.*)),
                encode(sha256(string_agg(h, ''::bytea ORDER BY h)), 'hex')
            FROM "{name}" t {joins}
            CROSS JOIN LATERAL (SELECT sha256(record_send(t.*)) AS h) hashes
            GROUP BY 1 ORDER BY 1
        """)
        )
        for project, count, size, seal in rows:
            scoped = str(project) if project else None
            counts.append({"table": name, "project_id": scoped, "rows": count, "bytes": size})
            if name not in LEDGER:
                state[f"{name}/{scoped}"] = seal
    return counts, digest(state)


def hard_references(db: Connection, graph: Graph) -> References:
    refs: References = defaultdict(set)
    for edge in graph.edges:
        if (edge.source, edge.target) == ("flow_symbol_references", "flow_reference_indexes"):
            continue
        if edge.target in {*CHILDREN, CACHE, WORKERS}:
            raise RetentionError("UNCLASSIFIED_INCOMING_REFERENCE")
        if edge.target not in RUNS | {"project_versions"} or edge.source in CHILDREN:
            continue
        label = f"{edge.source}.{','.join(edge.fields)}"
        for target in db.scalars(
            text(f"""
            SELECT DISTINCT r.id FROM "{edge.source}" s
            JOIN "{edge.target}" r ON {edge.join("s", "r")}
        """)
        ):
            refs[str(target)].add(label)
    for target in db.scalars(
        text("""
        SELECT DISTINCT r.id FROM flow_runs s JOIN flow_runs r
        ON s.project_version_id=r.project_version_id AND s.captured_latest_revision=r.revision
    """)
    ):
        refs[str(target)].add("flow_runs.captured_latest_revision")
    return refs


# Native ids occur in both canonical and compact spelling, including inside composite text keys.
_TOKEN = re.compile(r"[0-9a-f]{64}|[0-9a-f]{8}(?:-?[0-9a-f]{4}){3}-?[0-9a-f]{12}", re.I)


def soft_references(db: Connection) -> References:
    found: References = defaultdict(set)
    for name in sorted(SOFT):
        with db.execute(
            text(f'SELECT to_jsonb(t)::text FROM "{name}" t').execution_options(yield_per=64)
        ) as rows:
            for (body,) in rows:
                for match in _TOKEN.finditer(body):
                    key = match[0].lower()
                    found[key if len(key) == 64 else str(UUID(key))].add(name)
    return found


def _verified(db: Connection, project: UUID, snapshot: UUID, key: UUID, contract: str) -> bool:
    store = SqlAlchemyFlowStore(sessionmaker(bind=db))
    run = store.run(project, snapshot, key)
    if not run or digest(run.contract) != contract:
        return False
    expected = digest(
        {
            "snapshot": str(snapshot),
            "evidence": [str(run.flow_evidence_run_id), run.evidence_digest],
            "catalog": [str(run.catalog_run_id), run.catalog_digest],
            "architecture": [str(run.architecture_run_id), run.architecture_graph_digest],
            "contract": run.contract,
        }
    )
    if expected != run.input_authority_digest or not store.integrity(run)["verified"]:
        return False
    nodes, edges = store.graph(key)
    diagnostics = store.diagnostics(key)
    stored = db.scalars(
        text("""SELECT diagnostic_digest FROM flow_diagnostics
        WHERE flow_run_id=:key ORDER BY ordinal"""),
        {"key": key},
    )
    if [d.digest for d in diagnostics] != list(stored):
        return False
    evidence = {
        r.digest: FlowEvidenceItem(r.kind, tuple(r.refs), r.derived)
        for r in db.execute(
            text("""SELECT * FROM flow_evidence_items WHERE flow_run_id=:key"""), {"key": key}
        )
    }
    index = db.execute(
        text("SELECT * FROM flow_reference_indexes WHERE flow_run_id=:id"), {"id": key}
    ).first()
    if index is None:
        return False
    rebuilt = project_references(
        run.graph_digest or "", nodes, edges, unresolved_uses(nodes, edges)
    )
    if (
        index.contract != rebuilt.contract
        or index.graph_digest != run.graph_digest
        or index.row_count != len(rebuilt.references)
        or index.index_digest != rebuilt.digest
        or index.unresolved != rebuilt.unresolved
    ):
        return False
    rows = db.execute(
        text("""SELECT * FROM flow_symbol_references
        WHERE flow_run_id=:id ORDER BY ordinal"""),
        {"id": key},
    )
    seen = 0
    for ordinal, row in enumerate(rows):
        seen += 1
        if not (
            isinstance(row.conditions, list)
            and isinstance(row.lines, list)
            and isinstance(row.edges, list)
        ):
            return False
        ref = SymbolReference(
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
        if (
            row.ordinal != ordinal
            or ordinal >= index.row_count
            or ref.digest != row.reference_digest
            or ref != rebuilt.references[ordinal]
        ):
            return False
    if seen != index.row_count:
        return False
    return bool(
        run.portable_digest
        == graph_digest_of(
            tuple(nodes.values()),
            tuple(edges),
            tuple(diagnostics),
            evidence,
            portable=True,
            version=str(run.contract.get("flow_model") or FLOW_MODEL_VERSION),
        )
    )


def _flow(db: Connection, cutoff: datetime, hard: References, soft: References) -> list[Record]:
    result = []
    rows = db.execute(
        text("""
        SELECT r.*, pg_column_size(r.*) AS bytes,
            max(r.revision) OVER (PARTITION BY r.project_version_id) AS latest,
            (a.quarantined OR c.quarantined OR s.quarantined OR v.legacy_unverified
            OR a.graph_digest IS DISTINCT FROM r.architecture_graph_digest
            OR c.catalog_digest IS DISTINCT FROM r.catalog_digest
            OR e.evidence_digest IS DISTINCT FROM r.evidence_digest
            OR a.structural_analysis_id <> r.structural_analysis_id
            OR c.structural_analysis_id <> r.structural_analysis_id) AS suspect
        FROM flow_runs r JOIN project_versions v ON v.id=r.project_version_id
        JOIN architecture_runs a ON a.id=r.architecture_run_id
        JOIN semantic_catalog_runs c ON c.id=r.catalog_run_id
        JOIN structural_analyses s ON s.id=r.structural_analysis_id
        JOIN flow_evidence_runs e ON e.id=r.flow_evidence_run_id
        ORDER BY r.completed_at, r.id
    """)
    )
    for r in rows:
        key = str(r.id)
        reasons = set(hard[key]) | soft[key] | soft[r.graph_digest] | soft[r.portable_digest]
        if r.revision == r.latest:
            reasons.add("latest_revision")
        if r.completed_at >= cutoff:
            reasons.add("age")
        if r.suspect or r.outcome == "failed":
            reasons.add("unverified_or_failed")
        counts = {"flow_runs": 1}
        size = r.bytes
        for child, column in CHILDREN.items():
            summary = db.execute(
                text(f"""
                SELECT count(*), coalesce(sum(pg_column_size(t.*)),0), array_agg({column})
                FROM {child} t WHERE flow_run_id=:id
            """),
                {"id": r.id},
            ).one()
            counts[child] = summary[0]
            size += summary[1]
            for token in summary[2] or ():
                reasons.update(soft.get(token, ()))
        if sum(counts.values()) > MAX_ROWS:
            reasons.add("batch_limit")
        if not reasons and not _verified(
            db, r.project_id, r.project_version_id, r.id, r.contract_digest
        ):
            reasons.add("integrity_failed")
        result.append(
            {
                "table": "flow_runs",
                "id": key,
                "project_id": str(r.project_id),
                "graph_digest": r.graph_digest,
                "counts": counts,
                "bytes": size,
                "reasons": sorted(reasons),
            }
        )
    return result


def candidates(db: Connection, graph: Graph, cutoff: datetime) -> Record:
    hard = hard_references(db, graph)
    soft = soft_references(db)
    kept: list[Record] = []
    for name in sorted((RUNS - {"flow_runs"}) | {"project_versions"}):
        owner, joins = graph.owner(name)
        fields = graph.columns[name]
        flags = ["'lineage'"]
        if "quarantined" in fields:
            flags.append("CASE WHEN t.quarantined THEN 'quarantined' END")
        if name == "project_versions":
            flags.append("""CASE WHEN t.sequence=max(t.sequence) OVER (PARTITION BY t.project_id)
                THEN 'latest_snapshot' END""")
        for key, project, reasons in db.execute(
            text(f"""
            SELECT t.id, {owner}, ARRAY[{",".join(flags)}] FROM {name} t {joins} ORDER BY t.id
        """)
        ):
            refs = hard[str(key)] | soft[str(key)] | set(filter(None, reasons))
            kept.append(
                {"table": name, "id": str(key), "project_id": str(project), "reasons": sorted(refs)}
            )
    items = _flow(db, cutoff, hard, soft)
    for r in db.execute(
        text("""
        SELECT t.project_id,t.contract_digest,t.input_hash,t.created_at,
            pg_column_size(t.*) AS bytes,
            encode(sha256(record_send(t.*)),'hex') AS seal, e.input_hash IS NOT NULL AS used
        FROM embedding_vector_cache t LEFT JOIN
            (SELECT DISTINCT project_id,contract_digest,input_hash FROM chunk_embeddings) e
        USING (project_id,contract_digest,input_hash) ORDER BY t.created_at,1,2,3
    """)
    ):
        reasons = set(soft[r.input_hash])
        if r.used:
            reasons.add("chunk_embeddings.input_hash")
        if r.created_at >= cutoff:
            reasons.add("age")
        items.append(
            {
                "table": CACHE,
                "project_id": str(r.project_id),
                "contract_digest": r.contract_digest,
                "input_hash": r.input_hash,
                "digest": r.seal,
                "bytes": r.bytes,
                "counts": {CACHE: 1},
                "reasons": sorted(reasons),
            }
        )
    for r in db.execute(
        text("""
        SELECT id,stopped_at,seen_at,pg_column_size(t.*) AS bytes,
            encode(sha256(record_send(t.*)),'hex') AS seal
        FROM background_workers t ORDER BY stopped_at,id
    """)
    ):
        reasons = set(soft[str(r.id)])
        if r.stopped_at is None or max(r.stopped_at, r.seen_at) >= cutoff:
            reasons.add("not_stopped_or_recent")
        items.append(
            {
                "table": WORKERS,
                "id": str(r.id),
                "digest": r.seal,
                "bytes": r.bytes,
                "counts": {WORKERS: 1},
                "reasons": sorted(reasons),
            }
        )
    pending = bool(
        db.scalar(
            text(
                "SELECT EXISTS(SELECT FROM background_jobs WHERE "
                "state IN ('blocked','ready','running'))"
            )
        )
    )
    remove: list[Record] = []
    total = 0
    for item in items:
        n = sum(item["counts"].values())
        if pending:
            item["reasons"].append("background_jobs.unfinished")
        if not item["reasons"] and (len(remove) >= MAX_ITEMS or total + n > MAX_ROWS):
            item["reasons"].append("batch_limit")
        if item["reasons"]:
            kept.append(item)
        else:
            total += n
            remove.append(item)
    return {
        "remove": remove,
        "keep": kept,
        "reclaimable_rows": total,
        "reclaimable_bytes": sum(item["bytes"] for item in remove),
    }
