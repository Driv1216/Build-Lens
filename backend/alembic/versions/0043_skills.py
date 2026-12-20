"""Milestone G Stage 36: reusable engineering skills.

Additive and project scoped (composite project foreign keys throughout). Package source with
a reserved built-in namespace, immutable quarantined versions with content and closure
digests, pinned dependencies, terminal-only trust events, bounded chunked import sessions,
native skill runs with one durable step row per run and ordinal (at most one dispatching step
per run), a durable audit and one stored result per request and operation. Retained evidence
blocks rollback.
"""

from alembic import op

revision = "0043_skills"
down_revision = "0042_external"
branch_labels = None
depends_on = None

_BASE = """
        project_id UUID NOT NULL REFERENCES projects(id),
        id UUID NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (project_id,id),
        payload JSONB NOT NULL, fingerprint VARCHAR(64) NOT NULL,"""
_SLUG = "'^[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?$'"
_TABLES = (
    "skill_requests",
    "skill_audit_events",
    "skill_run_steps",
    "skill_runs",
    "skill_import_chunks",
    "skill_import_sessions",
    "skill_trust_events",
    "skill_dependencies",
    "skill_versions",
    "skill_packages",
)


def _page(table: str) -> None:
    op.execute(f"CREATE INDEX ix_{table}_page ON {table} (project_id,created_at,id)")


def upgrade() -> None:
    op.execute(f"""CREATE TABLE skill_packages ({_BASE}
        source TEXT NOT NULL, namespace TEXT NOT NULL, name TEXT NOT NULL,
        current_version UUID, revision INTEGER NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        UNIQUE (project_id,namespace,name),
        CHECK (source IN ('builtin','project','third_party')),
        CHECK ((source = 'builtin') = (namespace = 'builtin')),
        CHECK (source <> 'project' OR namespace = 'project'),
        CHECK (namespace ~ {_SLUG} AND name ~ {_SLUG}),
        CHECK (revision >= 1)
    )""")
    _page("skill_packages")
    op.execute(f"""CREATE TABLE skill_versions ({_BASE}
        package UUID NOT NULL, version TEXT NOT NULL,
        content_digest VARCHAR(64) NOT NULL, closure_digest VARCHAR(64) NOT NULL,
        source_revision TEXT, trust_status TEXT NOT NULL, guidance_only BOOLEAN NOT NULL,
        previous_version UUID, revision INTEGER NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        FOREIGN KEY (project_id,package) REFERENCES skill_packages(project_id,id),
        FOREIGN KEY (project_id,previous_version) REFERENCES skill_versions(project_id,id),
        UNIQUE (project_id,package,content_digest),
        CHECK (trust_status IN ('quarantined','approved','rejected','revoked')),
        CHECK (content_digest ~ '^[0-9a-f]{{64}}$' AND closure_digest ~ '^[0-9a-f]{{64}}$'),
        CHECK (revision >= 1)
    )""")
    _page("skill_versions")
    op.execute(
        "CREATE INDEX ix_skill_versions_trust ON skill_versions (project_id,trust_status)"
    )
    op.execute(
        "ALTER TABLE skill_packages ADD CONSTRAINT fk_skill_packages_current_version "
        "FOREIGN KEY (project_id,current_version) REFERENCES skill_versions(project_id,id)"
    )
    op.execute("""CREATE TABLE skill_dependencies (
        project_id UUID NOT NULL REFERENCES projects(id),
        version UUID NOT NULL, alias TEXT NOT NULL, dependency_version UUID NOT NULL,
        dependency_digest VARCHAR(64) NOT NULL, depth INTEGER NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (project_id,version,alias),
        FOREIGN KEY (project_id,version) REFERENCES skill_versions(project_id,id),
        FOREIGN KEY (project_id,dependency_version) REFERENCES skill_versions(project_id,id),
        CHECK (version <> dependency_version),
        CHECK (depth BETWEEN 2 AND 3)
    )""")
    op.execute(
        "CREATE INDEX ix_skill_dependencies_dependency "
        "ON skill_dependencies (project_id,dependency_version)"
    )
    op.execute(f"""CREATE TABLE skill_trust_events ({_BASE}
        version UUID NOT NULL, decision TEXT NOT NULL, closure_digest VARCHAR(64) NOT NULL,
        auth_channel TEXT NOT NULL, operator_trust TEXT NOT NULL,
        FOREIGN KEY (project_id,version) REFERENCES skill_versions(project_id,id),
        CHECK (decision IN ('approved','guidance_only','rejected','revoked','rolled_back')),
        CHECK (auth_channel = 'terminal'),
        CHECK (operator_trust = 'local_operator_is_project_owner')
    )""")
    _page("skill_trust_events")
    op.execute(
        "CREATE INDEX ix_skill_trust_events_version "
        "ON skill_trust_events (project_id,version,created_at)"
    )
    op.execute(f"""CREATE TABLE skill_import_sessions ({_BASE}
        request_id UUID NOT NULL, state TEXT NOT NULL,
        expected_total_bytes INTEGER NOT NULL, expected_digest VARCHAR(64) NOT NULL,
        received_bytes INTEGER NOT NULL, next_offset INTEGER NOT NULL,
        expires_at TIMESTAMPTZ NOT NULL, committed_version UUID, rejection_reason TEXT,
        revision INTEGER NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        FOREIGN KEY (project_id,committed_version) REFERENCES skill_versions(project_id,id),
        UNIQUE (project_id,request_id),
        CHECK (state IN ('open','complete','committed','rejected','expired')),
        CHECK (expected_total_bytes BETWEEN 1 AND 8388608),
        CHECK (received_bytes BETWEEN 0 AND expected_total_bytes),
        CHECK (next_offset = received_bytes),
        CHECK ((state = 'committed') = (committed_version IS NOT NULL)),
        CHECK (state <> 'rejected' OR rejection_reason IS NOT NULL),
        CHECK (revision >= 1)
    )""")
    _page("skill_import_sessions")
    op.execute("""CREATE TABLE skill_import_chunks (
        project_id UUID NOT NULL REFERENCES projects(id),
        session UUID NOT NULL, chunk_offset INTEGER NOT NULL, length INTEGER NOT NULL,
        digest VARCHAR(64) NOT NULL, data BYTEA NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (project_id,session,chunk_offset),
        FOREIGN KEY (project_id,session) REFERENCES skill_import_sessions(project_id,id),
        CHECK (chunk_offset >= 0),
        CHECK (length BETWEEN 1 AND 262144 AND length = octet_length(data))
    )""")
    op.execute(f"""CREATE TABLE skill_runs ({_BASE}
        request_id UUID NOT NULL, version UUID NOT NULL, state TEXT NOT NULL,
        verification_outcome TEXT NOT NULL, revision INTEGER NOT NULL,
        correlation_id VARCHAR(32) NOT NULL, pending_native_request_id UUID,
        steps_executed INTEGER NOT NULL, loaded_text_bytes INTEGER NOT NULL,
        evidence_bytes INTEGER NOT NULL, provider_calls INTEGER NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        FOREIGN KEY (project_id,version) REFERENCES skill_versions(project_id,id),
        UNIQUE (project_id,request_id),
        CHECK (state IN ('ready','waiting_approval','running','completed','failed','blocked',
                         'partial','cancelled')),
        CHECK (verification_outcome IN ('passed','failed','unverified','unavailable')),
        CHECK (steps_executed BETWEEN 0 AND 32),
        CHECK (loaded_text_bytes BETWEEN 0 AND 65536),
        CHECK (evidence_bytes >= 0 AND provider_calls >= 0),
        CHECK (state <> 'running' OR pending_native_request_id IS NOT NULL),
        CHECK (revision >= 1)
    )""")
    _page("skill_runs")
    op.execute(
        "CREATE INDEX ix_skill_runs_state ON skill_runs (project_id,state,updated_at)"
    )
    op.execute("""CREATE TABLE skill_run_steps (
        project_id UUID NOT NULL REFERENCES projects(id),
        run_id UUID NOT NULL, ordinal INTEGER NOT NULL, generation INTEGER NOT NULL,
        name TEXT NOT NULL, operation TEXT NOT NULL, capability TEXT NOT NULL,
        status TEXT NOT NULL, inputs JSONB NOT NULL, pending_native_request_id UUID,
        attempt_ref TEXT, result_ref TEXT, output_digest VARCHAR(64),
        loaded_ref_ids JSONB NOT NULL, bytes_loaded INTEGER NOT NULL,
        payload JSONB NOT NULL, fingerprint VARCHAR(64) NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (project_id,run_id,ordinal),
        FOREIGN KEY (project_id,run_id) REFERENCES skill_runs(project_id,id),
        CHECK (ordinal BETWEEN 0 AND 31),
        CHECK (generation >= 0),
        CHECK (status IN ('pending','dispatching','waiting_approval','satisfied','failed',
                          'unavailable','blocked','not_taken','cancelled')),
        CHECK (status <> 'dispatching' OR pending_native_request_id IS NOT NULL),
        CHECK (bytes_loaded BETWEEN 0 AND 65536),
        CHECK (operation NOT LIKE '%run_test%')
    )""")
    op.execute(
        "CREATE UNIQUE INDEX ux_skill_run_steps_dispatching "
        "ON skill_run_steps (project_id,run_id) WHERE status = 'dispatching'"
    )
    op.execute(f"""CREATE TABLE skill_audit_events ({_BASE}
        action TEXT NOT NULL, decision TEXT NOT NULL, subject_id UUID,
        CHECK (decision IN ('allowed','denied','recorded'))
    )""")
    _page("skill_audit_events")
    op.execute(
        "CREATE INDEX ix_skill_audit_subject ON skill_audit_events (project_id,subject_id)"
    )
    op.execute("""CREATE TABLE skill_requests (
        project_id UUID NOT NULL REFERENCES projects(id),
        request_id UUID NOT NULL,
        operation TEXT NOT NULL,
        content_hash VARCHAR(64) NOT NULL,
        response JSONB NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (project_id,request_id,operation)
    )""")


def downgrade() -> None:
    for table in _TABLES:
        op.execute(f"LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE")
    for table in _TABLES:
        op.execute(f"""DO $$ BEGIN IF EXISTS (SELECT 1 FROM {table}) THEN
            RAISE EXCEPTION 'Refusing to discard retained evidence';
        END IF; END $$""")
    op.execute(
        "ALTER TABLE skill_packages DROP CONSTRAINT fk_skill_packages_current_version"
    )
    for table in _TABLES:
        op.drop_table(table)
