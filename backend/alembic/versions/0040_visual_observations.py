"""Project-scoped visual observations. Retained evidence blocks rollback."""

from alembic import op

revision = "0040_visual_observations"
down_revision = "0039_multimodal_intelligence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE visual_references (
        project_id UUID NOT NULL REFERENCES projects(id),
        id UUID NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (project_id,id),
        revision UUID NOT NULL,
        FOREIGN KEY (project_id,revision) REFERENCES media_revisions(project_id,id),
        payload JSONB NOT NULL, fingerprint VARCHAR(64) NOT NULL,
        revoked_at TIMESTAMPTZ
    )""")
    op.execute(
        "CREATE INDEX ix_visual_references_page ON visual_references (project_id,created_at,id)"
    )
    op.execute("""CREATE TABLE visual_observations (
        project_id UUID NOT NULL REFERENCES projects(id),
        id UUID NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (project_id,id),
        payload JSONB NOT NULL, fingerprint VARCHAR(64) NOT NULL,
        run UUID NOT NULL, capture BYTEA NOT NULL,
        FOREIGN KEY (project_id,run) REFERENCES build_runs(project_id,id)
    )""")
    op.execute(
        "CREATE INDEX ix_visual_observations_page ON visual_observations (project_id,created_at,id)"
    )
    op.execute("""CREATE TABLE visual_findings (
        project_id UUID NOT NULL REFERENCES projects(id),
        id UUID NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (project_id,id),
        payload JSONB NOT NULL, fingerprint VARCHAR(64) NOT NULL,
        observation UUID NOT NULL,
        FOREIGN KEY(project_id,observation) REFERENCES visual_observations(project_id,id)
    )""")
    op.execute("CREATE INDEX ix_visual_findings_page ON visual_findings (project_id,created_at,id)")


def downgrade() -> None:
    op.execute("LOCK TABLE visual_findings IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM visual_findings) THEN
        RAISE EXCEPTION 'Refusing to discard retained evidence';
    END IF; END $$""")
    op.drop_table("visual_findings")
    op.execute("LOCK TABLE visual_observations IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM visual_observations) THEN
        RAISE EXCEPTION 'Refusing to discard retained evidence';
    END IF; END $$""")
    op.drop_table("visual_observations")
    op.execute("LOCK TABLE visual_references IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM visual_references) THEN
        RAISE EXCEPTION 'Refusing to discard retained evidence';
    END IF; END $$""")
    op.drop_table("visual_references")
