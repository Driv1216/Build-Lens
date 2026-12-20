"""Project-scoped visual verification. Retained evidence blocks rollback."""

from alembic import op

revision = "0041_visual_verification"
down_revision = "0040_visual_observations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE visual_coverage (
        project_id UUID NOT NULL REFERENCES projects(id),
        id UUID NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (project_id,id),
        payload JSONB NOT NULL, fingerprint VARCHAR(64) NOT NULL,
        plan UUID NOT NULL, revision UUID NOT NULL,
        FOREIGN KEY(project_id,plan,revision)
            REFERENCES engineering_plan_revisions(project_id,plan_id,id),
        UNIQUE(project_id,plan,revision)
    )""")
    op.execute("CREATE INDEX ix_visual_coverage_page ON visual_coverage (project_id,created_at,id)")
    op.execute("""CREATE TABLE visual_measurements (
        project_id UUID NOT NULL REFERENCES projects(id),
        id UUID NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (project_id,id),
        payload JSONB NOT NULL, fingerprint VARCHAR(64) NOT NULL,
        observation UUID NOT NULL,
        FOREIGN KEY(project_id,observation) REFERENCES visual_observations(project_id,id)
    )""")
    op.execute(
        "CREATE INDEX ix_visual_measurements_page ON visual_measurements (project_id,created_at,id)"
    )
    op.execute("""CREATE TABLE evaluation_media_groups (
        project_id UUID NOT NULL REFERENCES projects(id),
        id UUID NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (project_id,id),
        payload JSONB NOT NULL, fingerprint VARCHAR(64) NOT NULL,
        identity_digest TEXT NOT NULL, split TEXT NOT NULL,
        dataset UUID NOT NULL,
        FOREIGN KEY(project_id,dataset) REFERENCES evaluation_revisions(project_id,id),
        UNIQUE(project_id,identity_digest,dataset)
    )""")
    op.execute(
        "CREATE INDEX ix_evaluation_media_groups_page "
        "ON evaluation_media_groups (project_id,created_at,id)"
    )


def downgrade() -> None:
    op.execute("LOCK TABLE evaluation_media_groups IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM evaluation_media_groups) THEN
        RAISE EXCEPTION 'Refusing to discard retained evidence';
    END IF; END $$""")
    op.drop_table("evaluation_media_groups")
    op.execute("LOCK TABLE visual_measurements IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM visual_measurements) THEN
        RAISE EXCEPTION 'Refusing to discard retained evidence';
    END IF; END $$""")
    op.drop_table("visual_measurements")
    op.execute("LOCK TABLE visual_coverage IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT 1 FROM visual_coverage) THEN
        RAISE EXCEPTION 'Refusing to discard retained evidence';
    END IF; END $$""")
    op.drop_table("visual_coverage")
