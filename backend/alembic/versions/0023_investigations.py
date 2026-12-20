"""Shared native policy audit and fenced investigation checkpoints (additive)."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0023_investigations"
down_revision = "0022_engineering_plans"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "native_policy_decisions",
        sa.Column(
            "project_id",
            sa.Uuid(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    for kind in ("flow", "architecture"):
        for direction in ("source", "target"):
            op.create_index(
                f"ix_{kind}_agenda_{direction}",
                f"{kind}_edges",
                [f"{kind}_run_id", f"{direction}_key", "ordinal"],
            )

    for table in ("flow_module_facts", "flow_framework_facts"):
        op.create_index(
            "ix_" + table + "_proof_locator", table, ["flow_evidence_run_id", "locator", "ordinal"]
        )
    op.create_table(
        "investigations",
        sa.Column(
            "project_id",
            sa.Uuid(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("snapshot_id", sa.Uuid(), nullable=False),
        sa.Column("state", JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "snapshot_id"], ["project_versions.project_id", "project_versions.id"]
        ),
    )
    op.create_table(
        "investigation_leases",
        sa.Column(
            "project_id",
            sa.Uuid(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("fence", sa.BigInteger(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "investigation_events",
        sa.Column("project_id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), primary_key=True),
        sa.Column("sequence", sa.BigInteger(), primary_key=True),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "run_id"],
            ["investigations.project_id", "investigations.id"],
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("project_id", "run_id", "request_id", name="uq_investigation_request"),
    )
    op.create_table(
        "investigation_previews",
        sa.Column("project_id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), primary_key=True),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("payload", JSONB(), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id", "run_id"],
            ["investigations.project_id", "investigations.id"],
            ondelete="CASCADE",
        ),
    )

    op.create_table(
        "investigation_diagnostics",
        sa.Column("project_id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), primary_key=True),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("payload", JSONB(), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id", "run_id"],
            ["investigations.project_id", "investigations.id"],
            ondelete="CASCADE",
        ),
    )


def downgrade() -> None:
    if op.get_bind().execute(sa.text("SELECT 1 FROM investigations LIMIT 1")).first():
        raise RuntimeError("Export retained investigation evidence before downgrading.")
    for table in (
        "investigation_diagnostics",
        "investigation_previews",
        "investigation_events",
        "investigation_leases",
        "investigations",
    ):
        op.drop_table(table)
    if op.get_bind().execute(sa.text("SELECT 1 FROM native_policy_decisions LIMIT 1")).first():
        raise RuntimeError("Export retained policy evidence before downgrading.")
    for kind in ("flow", "architecture"):
        for direction in ("source", "target"):
            op.drop_index(f"ix_{kind}_agenda_{direction}", table_name=f"{kind}_edges")
    for table in ("flow_module_facts", "flow_framework_facts"):
        op.drop_index("ix_" + table + "_proof_locator", table_name=table)
    op.drop_table("native_policy_decisions")
