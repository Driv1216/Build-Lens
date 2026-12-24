"""Stage 39: durable background jobs on PostgreSQL.

Additive and project scoped. Jobs with their dependencies and append-only events, per-class
capacity, and worker liveness. Dead letters are jobs in state ``dead``, not a second table, and
nothing is deleted automatically. Retained jobs block rollback; capacity and liveness rows are
operational state and do not.
"""

from alembic import op

revision = "0045_background_jobs"
down_revision = "0044_reviews"
branch_labels = None
depends_on = None

_EVIDENCE = ("background_job_events", "background_job_dependencies", "background_jobs")
_SHA64 = "'^[0-9a-f]{64}$'"


def upgrade() -> None:
    op.execute("""CREATE TABLE job_classes (
        name TEXT PRIMARY KEY, capacity INTEGER NOT NULL,
        CHECK (capacity BETWEEN 1 AND 32)
    )""")
    op.execute("""INSERT INTO job_classes (name,capacity) VALUES
        ('structural',2),('database',2),('local_ml',1),('vm',1)""")
    op.execute(f"""CREATE TABLE background_jobs (
        project_id UUID NOT NULL REFERENCES projects(id),
        id UUID NOT NULL,
        seq BIGINT GENERATED ALWAYS AS IDENTITY,
        kind TEXT NOT NULL, contract TEXT NOT NULL,
        class TEXT NOT NULL REFERENCES job_classes(name),
        payload JSONB NOT NULL, fingerprint VARCHAR(64) NOT NULL,
        group_id UUID, group_fingerprint VARCHAR(64),
        state TEXT NOT NULL, dependency_policy TEXT NOT NULL,
        waiting INTEGER NOT NULL DEFAULT 0, failed_dependencies INTEGER NOT NULL DEFAULT 0,
        priority SMALLINT NOT NULL DEFAULT 100,
        run_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
        expires_at TIMESTAMPTZ NOT NULL,
        attempt INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL,
        fence BIGINT NOT NULL DEFAULT 0, worker_id UUID, lease_until TIMESTAMPTZ,
        cancel_requested BOOLEAN NOT NULL DEFAULT false,
        result JSONB, error_code TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
        started_at TIMESTAMPTZ, finished_at TIMESTAMPTZ,
        PRIMARY KEY (project_id,id),
        CHECK (octet_length(payload::text) <= 16384),
        CHECK (fingerprint ~ {_SHA64}),
        CHECK ((group_id IS NULL) = (group_fingerprint IS NULL)),
        CHECK (state IN ('blocked','ready','running','succeeded','dead','cancelled',
                         'dependency_failed')),
        CHECK (dependency_policy IN ('succeeded','settled')),
        CHECK (waiting >= 0 AND failed_dependencies >= 0),
        CHECK (attempt >= 0 AND max_attempts BETWEEN 1 AND 100),
        CHECK ((state = 'running') = (lease_until IS NOT NULL AND worker_id IS NOT NULL)),
        CHECK ((state = 'succeeded') = (result IS NOT NULL)),
        CHECK ((state IN ('succeeded','dead','cancelled','dependency_failed'))
               = (finished_at IS NOT NULL))
    )""")
    op.execute(
        "CREATE INDEX ix_background_jobs_ready ON background_jobs (class,priority,run_at,seq) "
        "WHERE state = 'ready'"
    )
    op.execute(
        "CREATE INDEX ix_background_jobs_lease ON background_jobs (class,lease_until) "
        "WHERE state = 'running'"
    )
    op.execute("CREATE INDEX ix_background_jobs_page ON background_jobs (project_id,seq)")
    op.execute(
        "CREATE INDEX ix_background_jobs_group ON background_jobs (project_id,group_id) "
        "WHERE group_id IS NOT NULL"
    )
    op.execute("""CREATE TABLE background_job_dependencies (
        project_id UUID NOT NULL, parent UUID NOT NULL, child UUID NOT NULL,
        PRIMARY KEY (project_id,parent,child),
        FOREIGN KEY (project_id,parent) REFERENCES background_jobs(project_id,id),
        FOREIGN KEY (project_id,child) REFERENCES background_jobs(project_id,id),
        CHECK (parent <> child)
    )""")
    op.execute(
        "CREATE INDEX ix_background_job_dependencies_child "
        "ON background_job_dependencies (project_id,child)"
    )
    op.execute("""CREATE TABLE background_job_events (
        project_id UUID NOT NULL, job_id UUID NOT NULL,
        sequence BIGINT GENERATED ALWAYS AS IDENTITY,
        kind TEXT NOT NULL, attempt INTEGER NOT NULL, payload JSONB NOT NULL,
        at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY (project_id,job_id,sequence),
        FOREIGN KEY (project_id,job_id) REFERENCES background_jobs(project_id,id),
        CHECK (octet_length(payload::text) <= 4096)
    )""")
    op.execute("""CREATE TABLE background_workers (
        id UUID PRIMARY KEY, classes TEXT[] NOT NULL, version TEXT NOT NULL,
        started_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
        seen_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
        draining BOOLEAN NOT NULL DEFAULT false, stopped_at TIMESTAMPTZ
    )""")


def downgrade() -> None:
    for table in _EVIDENCE:
        op.execute(f"LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE")
    for table in _EVIDENCE:
        op.execute(f"""DO $$ BEGIN IF EXISTS (SELECT 1 FROM {table}) THEN
            RAISE EXCEPTION 'Refusing to discard retained evidence';
        END IF; END $$""")
    for table in (*_EVIDENCE, "background_workers", "job_classes"):
        op.drop_table(table)
