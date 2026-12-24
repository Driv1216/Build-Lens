"""Incremental structural evidence: run coverage and a baseline lookup by artifact identity.

``structural_analyses.coverage`` stays NULL for runs that predate ``structural-coverage.v1``: they
are never rewritten, and NULL must not be read as complete coverage. The partial index serves the
search for the newest verified analysis of an artifact identity across all of a project's snapshots.

Coverage counts can be recomputed from the retained artifact rows, but not that a limit cost
a run evidence it used to have, nor whether that was accepted. Downgrade refuses to drop those.
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0052_incremental_evidence"
down_revision = "0050_flow_references"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("structural_analyses", sa.Column("coverage", JSONB(), nullable=True))
    op.create_check_constraint(
        "ck_structural_analyses_coverage",
        "structural_analyses",
        "coverage IS NULL OR jsonb_typeof(coverage) = 'object'",
    )
    op.create_index(
        "ix_artifact_analyses_verified_identity",
        "artifact_analyses",
        ["artifact_identity_id"],
        postgresql_where=sa.text("snapshot_verified AND outcome = 'parsed'"),
    )


def downgrade() -> None:
    op.execute("LOCK TABLE structural_analyses IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (
            SELECT 1 FROM structural_analyses WHERE coverage->>'activation' <> 'eligible') THEN
        RAISE EXCEPTION 'Refusing to discard retained evidence';
    END IF; END $$""")
    op.drop_index("ix_artifact_analyses_verified_identity", table_name="artifact_analyses")
    op.drop_constraint("ck_structural_analyses_coverage", "structural_analyses", type_="check")
    op.drop_column("structural_analyses", "coverage")
