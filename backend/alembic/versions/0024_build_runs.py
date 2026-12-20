"""Approved Build grants, fenced candidate state, and immutable transition events."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0024_build_runs"
down_revision = "0023_investigations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "build_runs",
        sa.Column("project_id", sa.Uuid(), primary_key=True),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("revision_id", sa.Uuid(), nullable=False),
        sa.Column("generation", sa.BigInteger(), nullable=False),
        sa.Column("state", JSONB(), nullable=False),
        sa.Column("state_digest", sa.String(64), nullable=False),
        sa.Column("status", sa.String(40), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "plan_id", "revision_id"],
            [
                "engineering_plan_revisions.project_id",
                "engineering_plan_revisions.plan_id",
                "engineering_plan_revisions.id",
            ],
        ),
        sa.CheckConstraint("generation >= 0", name="ck_build_generation"),
    )
    op.create_index(
        "uq_build_active_project",
        "build_runs",
        ["project_id"],
        unique=True,
        postgresql_where=sa.text("status <> 'cancelled'"),
    )
    op.create_table(
        "build_events",
        sa.Column("project_id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), primary_key=True),
        sa.Column("generation", sa.BigInteger(), primary_key=True),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(40), nullable=False),
        sa.Column("command_digest", sa.String(64), nullable=False),
        sa.Column("state", JSONB(), nullable=False),
        sa.Column("state_digest", sa.String(64), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "run_id"],
            ["build_runs.project_id", "build_runs.id"],
        ),
        sa.UniqueConstraint(
            "project_id", "run_id", "request_id", "action", name="uq_build_event_request_action"
        ),
    )
    op.create_index(
        "ix_build_event_request",
        "build_events",
        ["project_id", "run_id", "request_id", "generation"],
    )


def downgrade() -> None:
    if op.get_bind().execute(sa.text("SELECT 1 FROM build_runs LIMIT 1")).first():
        raise RuntimeError("Export retained Build evidence before downgrading.")
    op.drop_table("build_events")
    op.drop_table("build_runs")
