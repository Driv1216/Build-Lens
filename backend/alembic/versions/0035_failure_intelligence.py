"""failure intelligence."""

from alembic import op

revision = "0035_failure_intelligence"
down_revision = "0034_evaluation_foundation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE failure_incidents (
        project_id UUID NOT NULL,
        id UUID NOT NULL,
        payload JSONB NOT NULL,
        fingerprint VARCHAR(64) NOT NULL,
        created_at TIMESTAMPTZ DEFAULT now() NOT NULL,
        trace UUID NOT NULL,
        PRIMARY KEY (project_id, id),
        FOREIGN KEY (project_id) REFERENCES projects(id),
        FOREIGN KEY (project_id, trace) REFERENCES native_traces(project_id, id)
    )""")
    op.execute("""CREATE INDEX ix_failure_incidents_page
        ON failure_incidents (project_id, created_at, id)""")
    op.execute("""CREATE INDEX ix_failure_incidents_lookup
        ON failure_incidents (project_id, trace, created_at)""")
    op.execute("""CREATE TABLE failure_findings (
        project_id UUID NOT NULL,
        id UUID NOT NULL,
        payload JSONB NOT NULL,
        fingerprint VARCHAR(64) NOT NULL,
        created_at TIMESTAMPTZ DEFAULT now() NOT NULL,
        incident UUID NOT NULL,
        kind TEXT NOT NULL,
        PRIMARY KEY (project_id, id),
        FOREIGN KEY (project_id) REFERENCES projects(id),
        FOREIGN KEY (project_id, incident) REFERENCES failure_incidents(project_id, id)
    )""")
    op.execute("""CREATE INDEX ix_failure_findings_page
        ON failure_findings (project_id, created_at, id)""")
    op.execute("""CREATE INDEX ix_failure_findings_lookup
        ON failure_findings (project_id, incident, created_at)""")
    op.execute("""CREATE TABLE failure_regressions (
        project_id UUID NOT NULL,
        id UUID NOT NULL,
        payload JSONB NOT NULL,
        fingerprint VARCHAR(64) NOT NULL,
        created_at TIMESTAMPTZ DEFAULT now() NOT NULL,
        incident UUID NOT NULL,
        dataset UUID NOT NULL,
        PRIMARY KEY (project_id, id),
        FOREIGN KEY (project_id) REFERENCES projects(id),
        FOREIGN KEY (project_id, incident) REFERENCES failure_incidents(project_id, id),
        FOREIGN KEY (project_id, dataset) REFERENCES evaluation_revisions(project_id, id)
    )""")
    op.execute("""CREATE INDEX ix_failure_regressions_page
        ON failure_regressions (project_id, created_at, id)""")
    op.execute("""CREATE INDEX ix_failure_regressions_lookup
        ON failure_regressions (project_id, incident, created_at)""")


def downgrade() -> None:
    op.execute(
        "LOCK TABLE failure_regressions, failure_findings, failure_incidents "
        "IN ACCESS EXCLUSIVE MODE"
    )
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM failure_regressions)
            OR EXISTS (SELECT 1 FROM failure_findings)
            OR EXISTS (SELECT 1 FROM failure_incidents) THEN
            RAISE EXCEPTION 'Refusing to discard retained evidence';
        END IF;
    END $$""")
    op.drop_table("failure_regressions")
    op.drop_table("failure_findings")
    op.drop_table("failure_incidents")
