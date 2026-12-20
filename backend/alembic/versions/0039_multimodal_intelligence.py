"""Project-scoped multimodal intelligence. Retained evidence blocks rollback."""

from alembic import op

revision = "0039_multimodal_intelligence"
down_revision = "0038_multimodal_artifacts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE media_regions (
        project_id UUID NOT NULL REFERENCES projects(id),
        id UUID NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (project_id,id),
        revision UUID NOT NULL,
        FOREIGN KEY (project_id,revision) REFERENCES media_revisions(project_id,id),
        payload JSONB NOT NULL, fingerprint VARCHAR(64) NOT NULL,
        embedding vector, encoder TEXT NOT NULL,
        UNIQUE(project_id,revision,fingerprint,encoder)
    )""")
    op.execute("CREATE INDEX ix_media_regions_page ON media_regions (project_id,created_at,id)")
    op.execute("""CREATE TABLE media_relationships (
        project_id UUID NOT NULL REFERENCES projects(id),
        id UUID NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (project_id,id),
        revision UUID NOT NULL,
        FOREIGN KEY (project_id,revision) REFERENCES media_revisions(project_id,id),
        payload JSONB NOT NULL, fingerprint VARCHAR(64) NOT NULL
    )""")
    op.execute(
        "CREATE INDEX ix_media_relationships_page ON media_relationships (project_id,created_at,id)"
    )
    op.execute("""CREATE TABLE media_interpretations (
        project_id UUID NOT NULL REFERENCES projects(id),
        id UUID NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (project_id,id),
        revision UUID NOT NULL,
        FOREIGN KEY (project_id,revision) REFERENCES media_revisions(project_id,id),
        payload JSONB NOT NULL, fingerprint VARCHAR(64) NOT NULL
    )""")
    op.execute(
        "CREATE INDEX ix_media_interpretations_page "
        "ON media_interpretations (project_id,created_at,id)"
    )


def downgrade() -> None:
    op.execute("LOCK TABLE media_interpretations IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM media_interpretations) THEN
        RAISE EXCEPTION 'Refusing to discard retained evidence';
    END IF; END $$""")
    op.drop_table("media_interpretations")
    op.execute("LOCK TABLE media_relationships IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM media_relationships) THEN
        RAISE EXCEPTION 'Refusing to discard retained evidence';
    END IF; END $$""")
    op.drop_table("media_relationships")
    op.execute("LOCK TABLE media_regions IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM media_regions) THEN
        RAISE EXCEPTION 'Refusing to discard retained evidence';
    END IF; END $$""")
    op.drop_table("media_regions")
