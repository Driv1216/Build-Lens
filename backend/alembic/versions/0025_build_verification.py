"""Retained verification contracts, physical returns, and fenced reports."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0025_build_verification"
down_revision = "0024_build_runs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for name in ("build_verifications", "build_verification_events", "build_verification_receipts"):
        columns = [
            sa.Column("project_id", sa.Uuid(), primary_key=True),
            sa.Column("run_id", sa.Uuid(), primary_key=True),
        ]
        if name == "build_verifications":
            columns += [
                sa.Column("id", sa.Uuid(), primary_key=True),
                sa.Column("state", JSONB(), nullable=False),
                sa.Column("state_digest", sa.String(64), nullable=False),
            ]
        elif name == "build_verification_events":
            columns += [
                sa.Column("session_id", sa.Uuid(), primary_key=True),
                sa.Column("generation", sa.BigInteger(), primary_key=True),
                sa.Column("request_id", sa.Uuid(), nullable=False),
                sa.Column("command_digest", sa.String(64), nullable=False),
                sa.Column("state", JSONB(), nullable=False),
                sa.Column("state_digest", sa.String(64), nullable=False),
            ]
        else:
            columns += [
                sa.Column("id", sa.Uuid(), primary_key=True),
                sa.Column("session_id", sa.Uuid(), nullable=False),
                sa.Column("payload", JSONB(), nullable=False),
                sa.Column("payload_digest", sa.String(64), nullable=False),
            ]
        columns.append(
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            )
        )
        constraints = (
            [
                sa.ForeignKeyConstraint(
                    ["project_id", "run_id"], ["build_runs.project_id", "build_runs.id"]
                )
            ]
            if name == "build_verifications"
            else [
                sa.ForeignKeyConstraint(
                    ["project_id", "run_id", "session_id"],
                    [
                        "build_verifications.project_id",
                        "build_verifications.run_id",
                        "build_verifications.id",
                    ],
                )
            ]
        )
        op.create_table(name, *columns, *constraints)
    op.create_index(
        "ix_build_verification_request",
        "build_verification_events",
        ["project_id", "run_id", "request_id", "generation"],
    )


def downgrade() -> None:
    if op.get_bind().execute(sa.text("SELECT 1 FROM build_verifications LIMIT 1")).first():
        raise RuntimeError("Export retained verification evidence before downgrading.")
    op.drop_table("build_verification_receipts")
    op.drop_table("build_verification_events")
    op.drop_table("build_verifications")
