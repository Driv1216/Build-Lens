"""Project-scoped project memory."""

import sqlalchemy as sa

from alembic import op

revision = "0031_project_memory"
down_revision = "0030_strategy_approvals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE memory_entries (
    project_id UUID NOT NULL,
    id UUID NOT NULL,
    payload JSONB NOT NULL,
    fingerprint VARCHAR(64) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    head UUID NOT NULL,
    category TEXT NOT NULL,
    visibility TEXT NOT NULL,
    PRIMARY KEY (project_id, id),
    FOREIGN KEY(project_id) REFERENCES projects (id)
)""")
    op.execute(
        """CREATE INDEX ix_memory_entries_page ON memory_entries (project_id, created_at, id)"""
    )
    op.execute("""CREATE TABLE memory_revisions (
    project_id UUID NOT NULL,
    id UUID NOT NULL,
    payload JSONB NOT NULL,
    fingerprint VARCHAR(64) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    entry UUID NOT NULL,
    generation BIGINT NOT NULL,
    PRIMARY KEY (project_id, id),
    FOREIGN KEY(project_id, entry) REFERENCES memory_entries (project_id, id),
    UNIQUE (project_id, entry, generation),
    FOREIGN KEY(project_id) REFERENCES projects (id)
)""")
    op.execute(
        """CREATE INDEX ix_memory_revisions_page
        ON memory_revisions (project_id, created_at, id)"""
    )
    op.execute("""CREATE TABLE memory_relations (
    project_id UUID NOT NULL,
    id UUID NOT NULL,
    payload JSONB NOT NULL,
    fingerprint VARCHAR(64) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    source UUID NOT NULL,
    target UUID NOT NULL,
    PRIMARY KEY (project_id, id),
    FOREIGN KEY(project_id, source) REFERENCES memory_revisions (project_id, id),
    FOREIGN KEY(project_id, target) REFERENCES memory_revisions (project_id, id),
    FOREIGN KEY(project_id) REFERENCES projects (id)
)""")
    op.execute(
        """CREATE INDEX ix_memory_relations_page
        ON memory_relations (project_id, created_at, id)"""
    )
    op.execute("""CREATE TABLE memory_search_entries (
    project_id UUID NOT NULL,
    id UUID NOT NULL,
    body TEXT NOT NULL,
    anchor TEXT NOT NULL,
    PRIMARY KEY (project_id, id),
    FOREIGN KEY(project_id, id) REFERENCES memory_revisions (project_id, id)
)""")
    op.execute("""CREATE INDEX ix_memory_anchor ON memory_search_entries (project_id, anchor)""")
    op.execute(
        """CREATE INDEX ix_memory_lexical
        ON memory_search_entries USING gin (to_tsvector('simple'::regconfig, body))"""
    )
    op.execute("""CREATE TABLE knowledge_projection_progress (
    project_id UUID NOT NULL,
    id UUID NOT NULL,
    payload JSONB NOT NULL,
    fingerprint VARCHAR(64) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    stream TEXT NOT NULL,
    PRIMARY KEY (project_id, id),
    FOREIGN KEY(project_id) REFERENCES projects (id)
)""")
    op.execute(
        """CREATE INDEX ix_knowledge_projection_progress_page
        ON knowledge_projection_progress (project_id, created_at, id)"""
    )


def downgrade() -> None:
    for name in [
        "knowledge_projection_progress",
        "memory_search_entries",
        "memory_relations",
        "memory_revisions",
        "memory_entries",
    ]:
        if op.get_bind().scalar(sa.text(f"SELECT EXISTS (SELECT FROM {name} LIMIT 1)")):
            raise RuntimeError("Retained knowledge requires export before downgrade")
        op.drop_table(name)
