"""Project-scoped multimodal artifacts. Retained evidence blocks rollback."""

from alembic import op

revision = "0038_multimodal_artifacts"
down_revision = "0037_evaluation_members"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE media_revisions (
        project_id UUID NOT NULL REFERENCES projects(id),
        id UUID NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (project_id,id),
        payload JSONB NOT NULL, fingerprint VARCHAR(64) NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('reserved','staged','validated','stored',
            'published','available','abandoned')),
        parent UUID, FOREIGN KEY (project_id,parent) REFERENCES media_revisions(project_id,id),
        staged BYTEA, updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""")
    op.execute("CREATE INDEX ix_media_revisions_page ON media_revisions (project_id,created_at,id)")
    op.execute("""CREATE TABLE media_blobs (
        project_id UUID NOT NULL REFERENCES projects(id),
        id UUID NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (project_id,id),
        revision UUID NOT NULL,
        FOREIGN KEY (project_id,revision) REFERENCES media_revisions(project_id,id),
        page INTEGER NOT NULL CHECK(page BETWEEN 0 AND 16),
        sha TEXT NOT NULL, content BYTEA NOT NULL, UNIQUE(project_id,revision,page)
    )""")
    op.execute("CREATE INDEX ix_media_blobs_page ON media_blobs (project_id,created_at,id)")
    op.execute("""CREATE TABLE media_extractions (
        project_id UUID NOT NULL REFERENCES projects(id),
        id UUID NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (project_id,id),
        revision UUID NOT NULL,
        FOREIGN KEY (project_id,revision) REFERENCES media_revisions(project_id,id),
        payload JSONB NOT NULL, fingerprint VARCHAR(64) NOT NULL,
        UNIQUE(project_id,revision)
    )""")
    op.execute(
        "CREATE INDEX ix_media_extractions_page ON media_extractions (project_id,created_at,id)"
    )
    op.execute("""CREATE TABLE media_events (
        project_id UUID NOT NULL REFERENCES projects(id),
        id UUID NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (project_id,id),
        revision UUID NOT NULL,
        FOREIGN KEY (project_id,revision) REFERENCES media_revisions(project_id,id),
        payload JSONB NOT NULL, fingerprint VARCHAR(64) NOT NULL
    )""")
    op.execute("CREATE INDEX ix_media_events_page ON media_events (project_id,created_at,id)")


def downgrade() -> None:
    op.execute("LOCK TABLE media_events IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM media_events) THEN
        RAISE EXCEPTION 'Refusing to discard retained evidence';
    END IF; END $$""")
    op.drop_table("media_events")
    op.execute("LOCK TABLE media_extractions IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM media_extractions) THEN
        RAISE EXCEPTION 'Refusing to discard retained evidence';
    END IF; END $$""")
    op.drop_table("media_extractions")
    op.execute("LOCK TABLE media_blobs IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM media_blobs) THEN
        RAISE EXCEPTION 'Refusing to discard retained evidence';
    END IF; END $$""")
    op.drop_table("media_blobs")
    op.execute("LOCK TABLE media_revisions IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM media_revisions) THEN
        RAISE EXCEPTION 'Refusing to discard retained evidence';
    END IF; END $$""")
    op.drop_table("media_revisions")
