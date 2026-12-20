"""Retain provider-return metadata independently of candidate publication."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0027_build_agent_returns"
down_revision = "0026_build_candidate_facts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "build_agent_returns",
        sa.Column("project_id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), primary_key=True),
        sa.Column("attempt_id", sa.Uuid(), primary_key=True),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("payload_digest", sa.String(64), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "run_id"], ["build_runs.project_id", "build_runs.id"]
        ),
    )


def downgrade() -> None:
    if op.get_bind().execute(sa.text("SELECT 1 FROM build_agent_returns LIMIT 1")).first():
        raise RuntimeError("Export retained coding-agent records before downgrading.")
    op.drop_table("build_agent_returns")
