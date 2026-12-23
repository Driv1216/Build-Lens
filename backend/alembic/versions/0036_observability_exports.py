"""observability exports."""

from alembic import op

revision = "0036_observability_exports"
down_revision = "0035_failure_intelligence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE observability_exports (
        project_id UUID NOT NULL,
        id UUID NOT NULL,
        payload JSONB NOT NULL,
        fingerprint VARCHAR(64) NOT NULL,
        created_at TIMESTAMPTZ DEFAULT now() NOT NULL,
        state TEXT NOT NULL,
        purpose TEXT NOT NULL,
        PRIMARY KEY (project_id, id),
        FOREIGN KEY (project_id) REFERENCES projects(id)
    )""")
    op.execute("""CREATE INDEX ix_observability_exports_page
        ON observability_exports (project_id, created_at, id)""")
    op.execute("""CREATE INDEX ix_observability_exports_lookup
        ON observability_exports (project_id, state, created_at)""")
    op.execute("""CREATE TABLE observability_attempts (
        project_id UUID NOT NULL,
        id UUID NOT NULL,
        payload JSONB NOT NULL,
        fingerprint VARCHAR(64) NOT NULL,
        created_at TIMESTAMPTZ DEFAULT now() NOT NULL,
        export_id UUID NOT NULL,
        state TEXT NOT NULL,
        PRIMARY KEY (project_id, id),
        FOREIGN KEY (project_id) REFERENCES projects(id),
        FOREIGN KEY (project_id, export_id) REFERENCES observability_exports(project_id, id)
    )""")
    op.execute("""CREATE INDEX ix_observability_attempts_page
        ON observability_attempts (project_id, created_at, id)""")
    op.execute("""CREATE INDEX ix_observability_attempts_lookup
        ON observability_attempts (project_id, export_id, created_at)""")
    op.execute("""CREATE TABLE observability_feedback (
        project_id UUID NOT NULL,
        id UUID NOT NULL,
        payload JSONB NOT NULL,
        fingerprint VARCHAR(64) NOT NULL,
        created_at TIMESTAMPTZ DEFAULT now() NOT NULL,
        export_id UUID NOT NULL,
        remote TEXT NOT NULL,
        PRIMARY KEY (project_id, id),
        FOREIGN KEY (project_id) REFERENCES projects(id),
        FOREIGN KEY (project_id, export_id) REFERENCES observability_exports(project_id, id),
        UNIQUE (project_id, export_id, remote)
    )""")
    op.execute("""CREATE INDEX ix_observability_feedback_page
        ON observability_feedback (project_id, created_at, id)""")
    op.execute("""CREATE INDEX ix_observability_feedback_lookup
        ON observability_feedback (project_id, export_id, created_at)""")


def downgrade() -> None:
    op.execute(
        "LOCK TABLE observability_feedback, observability_attempts, observability_exports "
        "IN ACCESS EXCLUSIVE MODE"
    )
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM observability_feedback)
            OR EXISTS (SELECT 1 FROM observability_attempts)
            OR EXISTS (SELECT 1 FROM observability_exports) THEN
            RAISE EXCEPTION 'Refusing to discard retained evidence';
        END IF;
    END $$""")
    op.drop_table("observability_feedback")
    op.drop_table("observability_attempts")
    op.drop_table("observability_exports")
