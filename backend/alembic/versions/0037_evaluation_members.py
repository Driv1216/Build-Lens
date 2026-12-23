"""Index case provenance independently of display names."""

from alembic import op

revision = "0037_evaluation_members"
down_revision = "0036_observability_exports"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE evaluation_members (
        project_id UUID NOT NULL REFERENCES projects(id),
        id UUID NOT NULL,
        payload JSONB NOT NULL,
        fingerprint VARCHAR(64) NOT NULL,
        created_at TIMESTAMPTZ DEFAULT now() NOT NULL,
        dataset UUID NOT NULL,
        identity_digest TEXT NOT NULL,
        split TEXT NOT NULL,
        PRIMARY KEY (project_id, id),
        FOREIGN KEY (project_id, dataset) REFERENCES evaluation_revisions(project_id, id),
        UNIQUE (project_id, dataset, identity_digest)
    )""")
    op.execute("""CREATE INDEX ix_evaluation_members_identity
        ON evaluation_members (project_id, identity_digest)""")
    op.execute("""CREATE INDEX ix_evaluation_members_page
        ON evaluation_members (project_id, created_at, id)""")


def downgrade() -> None:
    op.execute("LOCK TABLE evaluation_members IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM evaluation_members) THEN
            RAISE EXCEPTION 'Refusing to discard evaluation membership';
        END IF;
    END $$""")
    op.drop_table("evaluation_members")
