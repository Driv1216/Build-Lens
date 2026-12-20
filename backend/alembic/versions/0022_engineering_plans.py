"""Add engineering plans, immutable revisions, approvals and native tool receipts."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0022_engineering_plans"
down_revision = "0021_impact_provenance"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint("uq_plan_snapshot_owner", "project_versions", ["project_id", "id"])
    for kind in ("architecture", "flow"):
        op.create_index(f"ix_{kind}_tool_locator", f"{kind}_nodes", [f"{kind}_run_id", "locator"])
    op.create_table(
        "engineering_plans",
        sa.Column(
            "project_id",
            sa.Uuid(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("state", JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_table(
        "engineering_plan_revisions",
        sa.Column("project_id", sa.Uuid(), primary_key=True),
        sa.Column("plan_id", sa.Uuid(), primary_key=True),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("snapshot_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id", "snapshot_id"],
            ["project_versions.project_id", "project_versions.id"],
        ),
        sa.Column("payload_digest", sa.String(64), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "plan_id"],
            ["engineering_plans.project_id", "engineering_plans.id"],
            ondelete="CASCADE",
        ),
    )
    op.create_table(
        "engineering_plan_approvals",
        sa.Column("project_id", sa.Uuid(), primary_key=True),
        sa.Column("plan_id", sa.Uuid(), primary_key=True),
        sa.Column("revision_id", sa.Uuid(), primary_key=True),
        sa.Column("revision_digest", sa.String(64), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "plan_id", "revision_id"],
            [
                "engineering_plan_revisions.project_id",
                "engineering_plan_revisions.plan_id",
                "engineering_plan_revisions.id",
            ],
            ondelete="CASCADE",
        ),
    )
    op.create_table(
        "native_tool_receipts",
        sa.Column(
            "project_id",
            sa.Uuid(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("snapshot_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id", "snapshot_id"],
            ["project_versions.project_id", "project_versions.id"],
        ),
        sa.Column("payload", JSONB(), nullable=False),
    )
    op.create_index(
        "ix_native_tool_receipts_scope", "native_tool_receipts", ["project_id", "snapshot_id"]
    )


def downgrade() -> None:
    for table in ("engineering_plans", "native_tool_receipts"):
        if op.get_bind().execute(sa.text(f"SELECT 1 FROM {table} LIMIT 1")).first():
            raise RuntimeError("Export retained planning evidence before downgrading.")
    for kind in ("architecture", "flow"):
        op.drop_index(f"ix_{kind}_tool_locator", table_name=f"{kind}_nodes")
    for table in (
        "native_tool_receipts",
        "engineering_plan_approvals",
        "engineering_plan_revisions",
        "engineering_plans",
    ):
        op.drop_table(table)
    op.drop_constraint("uq_plan_snapshot_owner", "project_versions", type_="unique")
