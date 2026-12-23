"""evaluation foundation."""

from alembic import op

revision = "0034_evaluation_foundation"
down_revision = "0033_native_traces"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE evaluation_revisions (
        project_id UUID NOT NULL,
        id UUID NOT NULL,
        payload JSONB NOT NULL,
        fingerprint VARCHAR(64) NOT NULL,
        created_at TIMESTAMPTZ DEFAULT now() NOT NULL,
        family TEXT NOT NULL,
        PRIMARY KEY (project_id, id),
        FOREIGN KEY (project_id) REFERENCES projects(id)
    )""")
    op.execute("""CREATE INDEX ix_evaluation_revisions_page
        ON evaluation_revisions (project_id, created_at, id)""")
    op.execute("""CREATE INDEX ix_evaluation_revisions_lookup
        ON evaluation_revisions (project_id, family, created_at)""")
    op.execute("""CREATE TABLE evaluation_experiments (
        project_id UUID NOT NULL,
        id UUID NOT NULL,
        payload JSONB NOT NULL,
        fingerprint VARCHAR(64) NOT NULL,
        created_at TIMESTAMPTZ DEFAULT now() NOT NULL,
        dataset UUID NOT NULL,
        state TEXT NOT NULL,
        PRIMARY KEY (project_id, id),
        FOREIGN KEY (project_id) REFERENCES projects(id),
        FOREIGN KEY (project_id, dataset) REFERENCES evaluation_revisions(project_id, id)
    )""")
    op.execute("""CREATE INDEX ix_evaluation_experiments_page
        ON evaluation_experiments (project_id, created_at, id)""")
    op.execute("""CREATE INDEX ix_evaluation_experiments_lookup
        ON evaluation_experiments (project_id, dataset, created_at)""")
    op.execute("""CREATE TABLE evaluation_trials (
        project_id UUID NOT NULL,
        id UUID NOT NULL,
        payload JSONB NOT NULL,
        fingerprint VARCHAR(64) NOT NULL,
        created_at TIMESTAMPTZ DEFAULT now() NOT NULL,
        experiment UUID NOT NULL,
        slot TEXT NOT NULL,
        state TEXT NOT NULL,
        PRIMARY KEY (project_id, id),
        FOREIGN KEY (project_id) REFERENCES projects(id),
        FOREIGN KEY (project_id, experiment) REFERENCES evaluation_experiments(project_id, id),
        UNIQUE (project_id, experiment, slot)
    )""")
    op.execute("""CREATE INDEX ix_evaluation_trials_page
        ON evaluation_trials (project_id, created_at, id)""")
    op.execute("""CREATE INDEX ix_evaluation_trials_lookup
        ON evaluation_trials (project_id, experiment, created_at)""")
    op.execute("""CREATE TABLE evaluation_reviews (
        project_id UUID NOT NULL,
        id UUID NOT NULL,
        payload JSONB NOT NULL,
        fingerprint VARCHAR(64) NOT NULL,
        created_at TIMESTAMPTZ DEFAULT now() NOT NULL,
        trial UUID NOT NULL,
        reviewer TEXT NOT NULL,
        PRIMARY KEY (project_id, id),
        FOREIGN KEY (project_id) REFERENCES projects(id),
        FOREIGN KEY (project_id, trial) REFERENCES evaluation_trials(project_id, id)
    )""")
    op.execute("""CREATE INDEX ix_evaluation_reviews_page
        ON evaluation_reviews (project_id, created_at, id)""")
    op.execute("""CREATE INDEX ix_evaluation_reviews_lookup
        ON evaluation_reviews (project_id, trial, created_at)""")
    op.execute("""CREATE TABLE evaluation_archives (
        project_id UUID NOT NULL,
        id UUID NOT NULL,
        payload JSONB NOT NULL,
        fingerprint VARCHAR(64) NOT NULL,
        created_at TIMESTAMPTZ DEFAULT now() NOT NULL,
        family TEXT NOT NULL,
        PRIMARY KEY (project_id, id),
        FOREIGN KEY (project_id) REFERENCES projects(id)
    )""")
    op.execute("""CREATE INDEX ix_evaluation_archives_page
        ON evaluation_archives (project_id, created_at, id)""")
    op.execute("""CREATE INDEX ix_evaluation_archives_lookup
        ON evaluation_archives (project_id, family, created_at)""")


def downgrade() -> None:
    op.execute(
        "LOCK TABLE evaluation_archives, evaluation_reviews, evaluation_trials, "
        "evaluation_experiments, evaluation_revisions IN ACCESS EXCLUSIVE MODE"
    )
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM evaluation_archives)
            OR EXISTS (SELECT 1 FROM evaluation_reviews)
            OR EXISTS (SELECT 1 FROM evaluation_trials)
            OR EXISTS (SELECT 1 FROM evaluation_experiments)
            OR EXISTS (SELECT 1 FROM evaluation_revisions) THEN
            RAISE EXCEPTION 'Refusing to discard retained evidence';
        END IF;
    END $$""")
    op.drop_table("evaluation_archives")
    op.drop_table("evaluation_reviews")
    op.drop_table("evaluation_trials")
    op.drop_table("evaluation_experiments")
    op.drop_table("evaluation_revisions")
