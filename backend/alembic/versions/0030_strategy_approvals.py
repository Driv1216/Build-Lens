"""Project-scoped strategy approvals."""

import sqlalchemy as sa

from alembic import op

revision = "0030_strategy_approvals"
down_revision = "0029_knowledge_foundation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE strategy_approvals (
    project_id UUID NOT NULL,
    id UUID NOT NULL,
    payload JSONB NOT NULL,
    fingerprint VARCHAR(64) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    plan UUID NOT NULL,
    revision UUID NOT NULL,
    strategy TEXT NOT NULL,
    PRIMARY KEY (project_id, id),
    FOREIGN KEY(project_id, plan, revision)
        REFERENCES engineering_plan_revisions (project_id, plan_id, id),
    FOREIGN KEY(project_id) REFERENCES projects (id)
)""")
    op.execute(
        """CREATE INDEX ix_strategy_approvals_page
        ON strategy_approvals (project_id, created_at, id)"""
    )
    op.execute("""CREATE TABLE claim_exceptions (
    project_id UUID NOT NULL,
    id UUID NOT NULL,
    payload JSONB NOT NULL,
    fingerprint VARCHAR(64) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    plan UUID NOT NULL,
    revision UUID NOT NULL,
    strategy TEXT NOT NULL,
    PRIMARY KEY (project_id, id),
    FOREIGN KEY(project_id, plan, revision)
        REFERENCES engineering_plan_revisions (project_id, plan_id, id),
    FOREIGN KEY(project_id) REFERENCES projects (id)
)""")
    op.execute(
        """CREATE INDEX ix_claim_exceptions_page
        ON claim_exceptions (project_id, created_at, id)"""
    )
    op.execute("""CREATE TABLE strategy_authority_state (
    project_id UUID NOT NULL,
    plan UUID NOT NULL,
    revision UUID NOT NULL,
    strategy TEXT NOT NULL,
    approval UUID NOT NULL,
    generation BIGINT NOT NULL,
    PRIMARY KEY (project_id, plan, revision, strategy),
    FOREIGN KEY(project_id, approval) REFERENCES strategy_approvals (project_id, id),
    FOREIGN KEY(project_id, plan, revision)
        REFERENCES engineering_plan_revisions (project_id, plan_id, id)
)""")


def downgrade() -> None:
    for name in ["strategy_authority_state", "claim_exceptions", "strategy_approvals"]:
        if op.get_bind().scalar(sa.text(f"SELECT EXISTS (SELECT FROM {name} LIMIT 1)")):
            raise RuntimeError("Retained knowledge requires export before downgrade")
        op.drop_table(name)
