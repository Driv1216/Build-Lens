"""Content-addressed embedding vectors, so an interrupted preparation can continue.

``embedding_vector_cache`` is keyed by project, embedding contract and text hash. It is filled
while a preparation runs and, here, from the active embedding runs, whose vectors stay usable after
a processing contract change because a vector depends only on its text and its embedding contract.
Embedding rows gain the origin ``cached``. Dropping the cache loses no evidence; rows that name the
new origin do block a rollback, because the older schema cannot describe them.
"""

from alembic import op

revision = "0049_embedding_cache"
down_revision = "0048_lexical_documents"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE embedding_vector_cache (
        project_id UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        contract_digest VARCHAR(64) NOT NULL,
        input_hash VARCHAR(64) NOT NULL,
        dimensions INTEGER NOT NULL,
        embedding vector NOT NULL,
        window_count INTEGER NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (project_id, contract_digest, input_hash),
        CONSTRAINT ck_embedding_cache_positive CHECK (dimensions > 0 AND window_count > 0),
        CONSTRAINT ck_embedding_cache_hashes CHECK (
            contract_digest ~ '^[0-9a-f]{64}$' AND input_hash ~ '^[0-9a-f]{64}$'),
        CONSTRAINT ck_embedding_cache_dims CHECK (vector_dims(embedding) = dimensions),
        CONSTRAINT ck_embedding_cache_unit_norm CHECK (
            abs(vector_norm(embedding) - 1.0) <= 0.0001)
    )""")
    op.execute("""INSERT INTO embedding_vector_cache
            (project_id, contract_digest, input_hash, dimensions, embedding, window_count)
        SELECT DISTINCT ON (e.project_id, e.contract_digest, e.input_hash)
            e.project_id, e.contract_digest, e.input_hash, e.dimensions, e.embedding, e.window_count
        FROM chunk_embeddings e
        JOIN embedding_runs r ON r.id = e.embedding_run_id
        JOIN project_versions v ON v.active_embedding_run_id = r.id
        WHERE r.outcome = 'complete' AND NOT r.superseded AND NOT r.quarantined
        ORDER BY e.project_id, e.contract_digest, e.input_hash, v.sequence DESC, e.id""")
    op.drop_constraint("ck_chunk_embeddings_mode", "chunk_embeddings", type_="check")
    op.create_check_constraint(
        "ck_chunk_embeddings_mode",
        "chunk_embeddings",
        "execution_mode IN ('generated', 'reused', 'cached')",
    )


def downgrade() -> None:
    op.execute("LOCK TABLE chunk_embeddings IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (
            SELECT 1 FROM chunk_embeddings WHERE execution_mode = 'cached') THEN
        RAISE EXCEPTION 'Refusing to discard retained evidence';
    END IF; END $$""")
    op.drop_constraint("ck_chunk_embeddings_mode", "chunk_embeddings", type_="check")
    op.create_check_constraint(
        "ck_chunk_embeddings_mode", "chunk_embeddings", "execution_mode IN ('generated', 'reused')"
    )
    op.drop_table("embedding_vector_cache")
