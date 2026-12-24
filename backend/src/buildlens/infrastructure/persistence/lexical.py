"""Lexical v2: weighted documents and BM25F ranking in plain PostgreSQL.

One document per chunk holds two fields. The header (weight A) is the path, qualified symbol
name, heading path and JSON path; the content (weight D) is the chunk text. Both are split at
camelCase and at every non-alphanumeric character, then stemmed with the ``english``
configuration. PostgreSQL's own ranking functions know nothing about the rest of the corpus, so
the score is computed here from the document frequencies of the searched run.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import Float, Table, Uuid, column, delete, text
from sqlalchemy.orm import Session

from buildlens.domain.retrieval import LEXICAL_V2
from buildlens.infrastructure.persistence.bulk import refresh_statistics
from buildlens.infrastructure.persistence.models import ChunkLexicalDocumentRecord

_WRITE = text("""INSERT INTO chunk_lexical_documents
    (chunk_id, processing_run_id, contract, document, document_length)
SELECT built.chunk_id, built.processing_run_id, :contract, built.document,
    coalesce((SELECT sum(cardinality(term.positions)) FROM unnest(built.document) term), 0)
FROM (
    SELECT chunk.id AS chunk_id, owner.processing_run_id,
        setweight(to_tsvector('pg_catalog.english', public.buildlens_lexical_normalize_v2(
            concat_ws(' ', owner.locator, symbol.qualified_name,
                array_to_string(chunk.heading_path, ' '), chunk.json_path))), 'A')
        || setweight(to_tsvector('pg_catalog.english',
            public.buildlens_lexical_normalize_v2(chunk.content)), 'D') AS document
    FROM chunks chunk
    JOIN artifact_processings owner ON owner.id = chunk.artifact_processing_id
    LEFT JOIN symbols symbol ON symbol.id = chunk.symbol_id
        AND symbol.artifact_analysis_id = chunk.structural_artifact_analysis_id
    WHERE owner.processing_run_id = :run
) built""")

# The wrapping SELECT keeps the statement inside the native work meter, which only meters SELECT.
_PARSE = text("""SELECT * FROM (
    SELECT ARRAY(
        SELECT lexeme FROM unnest(to_tsvector(
            'pg_catalog.english', public.buildlens_lexical_normalize_v2(:query)))
        ORDER BY lexeme COLLATE "C"
    ) AS terms,
    EXISTS (
        SELECT 1 FROM chunk_lexical_documents
        WHERE processing_run_id = :run AND contract = :contract
    ) AS indexed
) parsed""")

# Terms are summed in one fixed order, so equal documents get bit-identical scores and ties fall
# to the stable key.
_SCORES = text("""WITH corpus AS (
        SELECT count(*)::float8 AS documents, avg(document_length)::float8 AS average_length
        FROM chunk_lexical_documents WHERE processing_run_id = :lexical_run
    ), candidates AS MATERIALIZED (
        SELECT chunk_id, document_length, document FROM chunk_lexical_documents
        WHERE processing_run_id = :lexical_run AND document @@ CAST(:lexical_query AS tsquery)
    ), frequencies AS MATERIALIZED (
        SELECT c.chunk_id, c.document_length, t.lexeme,
            CAST(:header_weight AS float8) * f.header AS header, f.content
        FROM candidates c
        CROSS JOIN LATERAL unnest(c.document) t
        CROSS JOIN LATERAL (
            SELECT (count(*) FILTER (WHERE weight = 'A'))::float8 AS header,
                (count(*) FILTER (WHERE weight = 'D'))::float8 AS content
            FROM unnest(t.weights) weight
        ) f
        WHERE t.lexeme = ANY(CAST(:lexical_terms AS text[]))
    ), rarity AS (
        SELECT lexeme,
            ln(1 + ((SELECT documents FROM corpus) - count(*) + 0.5) / (count(*) + 0.5)) AS idf
        FROM frequencies GROUP BY lexeme
    ), scaled AS (
        SELECT f.chunk_id, f.lexeme, f.header, f.content,
            r.idf * (CAST(:k1 AS float8) + 1) / (f.header + f.content + CAST(:k1 AS float8) * (
                1 - CAST(:b AS float8) + CAST(:b AS float8) * f.document_length / n.average_length
            )) AS scale
        FROM frequencies f JOIN rarity r USING (lexeme) CROSS JOIN corpus n
    )
    SELECT chunk_id,
        sum(scale * (header + content) ORDER BY lexeme COLLATE "C") AS score,
        sum(scale * header ORDER BY lexeme COLLATE "C") AS header_score,
        sum(scale * content ORDER BY lexeme COLLATE "C") AS content_score
    FROM scaled GROUP BY chunk_id""").columns(
    column("chunk_id", Uuid(as_uuid=True)),
    column("score", Float),
    column("header_score", Float),
    column("content_score", Float),
)


@dataclass(frozen=True, slots=True)
class LexicalQuery:
    terms: tuple[str, ...]
    indexed: bool

    def parameters(self, run_id: UUID) -> dict[str, Any]:
        return {
            "lexical_run": run_id,
            "lexical_terms": list(self.terms),
            "lexical_query": " | ".join("'" + term.replace("'", "''") + "'" for term in self.terms),
            "header_weight": LEXICAL_V2.header_weight,
            "k1": LEXICAL_V2.k1,
            "b": LEXICAL_V2.b,
        }


def write_documents(session: Session, run_id: UUID, replaces: UUID | None) -> None:
    """Index a newly active run in the caller's transaction and drop the run it replaces."""
    if replaces is not None:
        session.execute(
            delete(ChunkLexicalDocumentRecord).where(
                ChunkLexicalDocumentRecord.processing_run_id == replaces
            )
        )
    written = session.connection().execute(
        _WRITE, {"run": run_id, "contract": LEXICAL_V2.document_contract}
    )
    table = ChunkLexicalDocumentRecord.__table__
    assert isinstance(table, Table)
    refresh_statistics(session, table, written.rowcount)


def parse_query(session: Session, run_id: UUID, query: str) -> LexicalQuery:
    """The distinct indexed words of a question. A question of stop words alone has none."""
    row = session.execute(
        _PARSE, {"query": query, "run": run_id, "contract": LEXICAL_V2.document_contract}
    ).one()
    return LexicalQuery(tuple(row.terms), bool(row.indexed))


def scores(query: LexicalQuery, run_id: UUID) -> Any:
    """BM25F over one run as a derived table, one row per chunk that holds any of the terms."""
    return _SCORES.bindparams(**query.parameters(run_id)).subquery("lexical_scores")
