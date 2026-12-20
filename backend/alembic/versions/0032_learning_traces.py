"""Project-scoped learning traces."""

import sqlalchemy as sa

from alembic import op

revision = "0032_learning_traces"
down_revision = "0031_project_memory"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE learning_manifests (
    project_id UUID NOT NULL,
    id UUID NOT NULL,
    payload JSONB NOT NULL,
    fingerprint VARCHAR(64) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    root TEXT NOT NULL,
    PRIMARY KEY (project_id, id),
    FOREIGN KEY(project_id) REFERENCES projects (id)
)""")
    op.execute(
        """CREATE INDEX ix_learning_manifests_page
        ON learning_manifests (project_id, created_at, id)"""
    )
    op.execute("""CREATE TABLE learning_explanations (
    project_id UUID NOT NULL,
    id UUID NOT NULL,
    payload JSONB NOT NULL,
    fingerprint VARCHAR(64) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    manifest UUID NOT NULL,
    PRIMARY KEY (project_id, id),
    FOREIGN KEY(project_id, manifest) REFERENCES learning_manifests (project_id, id),
    FOREIGN KEY(project_id) REFERENCES projects (id)
)""")
    op.execute(
        """CREATE INDEX ix_learning_explanations_page
        ON learning_explanations (project_id, created_at, id)"""
    )


def downgrade() -> None:
    for name in ["learning_explanations", "learning_manifests"]:
        if op.get_bind().scalar(sa.text(f"SELECT EXISTS (SELECT FROM {name} LIMIT 1)")):
            raise RuntimeError("Retained knowledge requires export before downgrade")
        op.drop_table(name)
