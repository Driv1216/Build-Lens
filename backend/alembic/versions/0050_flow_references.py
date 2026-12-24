"""Flow references: who uses a symbol, projected from one flow run's edges.

``flow_symbol_references`` holds nothing that ``flow_edges`` does not say; it is rebuilt from them
when absent, so a downgrade may drop it. ``flow_explanation_claims.structure`` is the claim a model
selected before BuildLens rendered it, and exists nowhere else: downgrade refuses to drop those.
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0050_flow_references"
down_revision = "0049_embedding_cache"
branch_labels = None
depends_on = None

_HEX = "~ '^[0-9a-f]{64}$'"


def upgrade() -> None:
    op.create_table(
        "flow_reference_indexes",
        sa.Column("flow_run_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("contract", sa.String(64), nullable=False),
        sa.Column("graph_digest", sa.String(64), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("unresolved", JSONB(), nullable=False),
        sa.Column("index_digest", sa.String(64), nullable=False),
        sa.PrimaryKeyConstraint("flow_run_id"),
        sa.ForeignKeyConstraint(
            ["flow_run_id"], ["flow_runs.id"], name="fk_flow_reference_indexes_run",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            f"graph_digest {_HEX} AND index_digest {_HEX}", name="ck_flow_reference_indexes_digest"
        ),
        sa.CheckConstraint("row_count >= 0", name="ck_flow_reference_indexes_count"),
    )  # fmt: skip
    op.create_table(
        "flow_symbol_references",
        sa.Column("flow_run_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("source_key", sa.Text(), nullable=False),
        sa.Column("target_key", sa.Text(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("tier", sa.String(16), nullable=False),
        sa.Column("conditions", JSONB(), nullable=False),
        sa.Column("sites", sa.Integer(), nullable=False),
        sa.Column("lines", JSONB(), nullable=False),
        sa.Column("edges", JSONB(), nullable=False),
        sa.Column("edge_count", sa.Integer(), nullable=False),
        sa.Column("reference_digest", sa.String(64), nullable=False),
        sa.PrimaryKeyConstraint("flow_run_id", "ordinal"),
        sa.ForeignKeyConstraint(
            ["flow_run_id"], ["flow_reference_indexes.flow_run_id"],
            name="fk_flow_symbol_references_index", ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "tier IN ('observed', 'derived', 'inferred', 'unknown')",
            name="ck_flow_symbol_references_tier",
        ),
        sa.CheckConstraint(
            "sites >= 1 AND edge_count >= 1", name="ck_flow_symbol_references_counts"
        ),
        sa.CheckConstraint(f"reference_digest {_HEX}", name="ck_flow_symbol_references_digest"),
    )  # fmt: skip
    op.create_index(
        "ix_flow_symbol_references_target",
        "flow_symbol_references",
        ["flow_run_id", "target_key", "ordinal"],
    )
    op.create_index(
        "ix_flow_symbol_references_source",
        "flow_symbol_references",
        ["flow_run_id", "source_key", "ordinal"],
    )
    op.add_column("flow_explanation_claims", sa.Column("structure", JSONB(), nullable=True))


def downgrade() -> None:
    op.execute("LOCK TABLE flow_explanation_claims IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (
            SELECT 1 FROM flow_explanation_claims WHERE structure IS NOT NULL) THEN
        RAISE EXCEPTION 'Refusing to discard retained evidence';
    END IF; END $$""")
    op.drop_column("flow_explanation_claims", "structure")
    op.drop_table("flow_symbol_references")
    op.drop_table("flow_reference_indexes")
