"""Lexical v2: one weighted search document per chunk of an active processing run.

``chunk_lexical_documents`` is derived data. It is rebuilt with every processing publication and
filled here for the runs that are active now, so ``stage8.retrieval.v2`` works without a rebuild.
Migration 0009 and its v1 function and indexes stay as they are. Rolling back drops the documents:
they repeat retained chunks and hold no evidence of their own.
"""

from alembic import op

revision = "0048_lexical_documents"
down_revision = "0047_model_routing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # camelCase words are split, then everything that is not a letter or digit becomes a space, so
    # getUser, get_user and "get user" index the same words.
    op.execute(
        r"""
        CREATE FUNCTION public.buildlens_lexical_normalize_v2(value text)
        RETURNS text
        LANGUAGE sql
        IMMUTABLE
        PARALLEL SAFE
        STRICT
        AS $function$
          SELECT regexp_replace(
            regexp_replace(
              regexp_replace(
                value, '([A-Z]+)([A-Z][a-z])', '\1 \2', 'g'
              ),
              '([a-z0-9])([A-Z])', '\1 \2', 'g'
            ),
            '[^[:alnum:]]+', ' ', 'g'
          )
        $function$
        """
    )
    op.execute("""CREATE TABLE chunk_lexical_documents (
        chunk_id UUID PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
        processing_run_id UUID NOT NULL REFERENCES processing_runs(id) ON DELETE CASCADE,
        contract VARCHAR(64) NOT NULL,
        document TSVECTOR NOT NULL,
        document_length INTEGER NOT NULL,
        CONSTRAINT ck_chunk_lexical_documents_length CHECK (document_length >= 0)
    )""")
    op.execute(
        """INSERT INTO chunk_lexical_documents
            (chunk_id, processing_run_id, contract, document, document_length)
        SELECT built.chunk_id, built.processing_run_id, 'lexical-document.v2', built.document,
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
            WHERE owner.processing_run_id IN (
                SELECT active_processing_run_id FROM project_versions
                WHERE active_processing_run_id IS NOT NULL)
        ) built"""
    )
    op.execute(
        "CREATE INDEX ix_chunk_lexical_documents_document "
        "ON chunk_lexical_documents USING gin (document)"
    )
    op.execute(
        "CREATE INDEX ix_chunk_lexical_documents_run "
        "ON chunk_lexical_documents (processing_run_id, document_length)"
    )


def downgrade() -> None:
    op.drop_table("chunk_lexical_documents")
    op.execute("DROP FUNCTION public.buildlens_lexical_normalize_v2(text)")
