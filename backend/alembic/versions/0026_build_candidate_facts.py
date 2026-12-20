"""Separate lazy candidate declaration cache, scoped to the private Build run."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0026_build_candidate_facts"
down_revision = "0025_build_verification"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "build_candidate_facts",
        sa.Column("project_id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), primary_key=True),
        sa.Column("contract", sa.String(64), primary_key=True),
        sa.Column("path", sa.String(1024), primary_key=True),
        sa.Column("blob", sa.String(64), primary_key=True),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("payload_digest", sa.String(64), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id", "run_id"],
            ["build_runs.project_id", "build_runs.id"],
        ),
    )


def downgrade() -> None:
    op.drop_table("build_candidate_facts")
