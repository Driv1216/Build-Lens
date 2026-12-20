"""Milestone G Stage 35: governed connections, catalogs, previews, approvals and attempts.

Additive and project scoped (composite project foreign keys throughout). One approval per
preview, one attempt per approval, one unresolved attempt per target, one stored result per
request and operation. Retained evidence blocks rollback.
"""

from alembic import op

revision = "0042_external"
down_revision = "0041_visual_verification"
branch_labels = None
depends_on = None

_BASE = """
        project_id UUID NOT NULL REFERENCES projects(id),
        id UUID NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (project_id,id),
        payload JSONB NOT NULL, fingerprint VARCHAR(64) NOT NULL,"""
_UNRESOLVED = (
    "state IN ('admitted','dispatching','delivery_unknown') "
    "AND reconciliation NOT IN ('confirmed_delivered','confirmed_not_delivered')"
)
_TABLES = (
    "external_requests",
    "external_audit_events",
    "external_reconciliations",
    "external_observations",
    "external_attempts",
    "external_approvals",
    "external_previews",
    "external_ci_profiles",
    "external_catalog_entries",
    "external_connections",
)


def _page(table: str) -> None:
    op.execute(f"CREATE INDEX ix_{table}_page ON {table} (project_id,created_at,id)")


def upgrade() -> None:
    op.execute(f"""CREATE TABLE external_connections ({_BASE}
        provider TEXT NOT NULL, origin TEXT NOT NULL, resource TEXT NOT NULL,
        tenant TEXT NOT NULL, subject TEXT, credential_ref TEXT,
        grant_generation INTEGER NOT NULL, status TEXT NOT NULL, revision INTEGER NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now(), revoked_at TIMESTAMPTZ,
        CHECK (provider IN ('github','github_actions','jira','confluence','grafana_cloud',
                            'google_cloud')),
        CHECK (status IN ('pending_authorization','active','suspended','revoked')),
        CHECK (grant_generation >= 1 AND revision >= 1)
    )""")
    _page("external_connections")
    op.execute(
        "CREATE INDEX ix_external_connections_subject "
        "ON external_connections (project_id,subject,grant_generation)"
    )
    op.execute(
        "CREATE UNIQUE INDEX ux_external_connections_source "
        "ON external_connections (project_id,provider,origin,resource,tenant) "
        "WHERE status <> 'revoked'"
    )
    op.execute(f"""CREATE TABLE external_catalog_entries ({_BASE}
        connection UUID NOT NULL, grant_generation INTEGER NOT NULL,
        namespace VARCHAR(64) NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL,
        entry_digest VARCHAR(64) NOT NULL, review_status TEXT NOT NULL,
        reviewed_at TIMESTAMPTZ, expires_at TIMESTAMPTZ NOT NULL, superseded_at TIMESTAMPTZ,
        FOREIGN KEY (project_id,connection) REFERENCES external_connections(project_id,id),
        CHECK (kind IN ('tool','resource','prompt')),
        CHECK (review_status IN ('quarantined','approved','rejected'))
    )""")
    _page("external_catalog_entries")
    op.execute(
        "CREATE INDEX ix_external_catalog_generation "
        "ON external_catalog_entries (project_id,connection,grant_generation)"
    )
    op.execute(
        "CREATE UNIQUE INDEX ux_external_catalog_current "
        "ON external_catalog_entries (project_id,connection,grant_generation,kind,name) "
        "WHERE superseded_at IS NULL"
    )
    op.execute(f"""CREATE TABLE external_ci_profiles ({_BASE}
        connection UUID NOT NULL, profile_digest VARCHAR(64) NOT NULL,
        review_status TEXT NOT NULL, revision INTEGER NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        FOREIGN KEY (project_id,connection) REFERENCES external_connections(project_id,id),
        CHECK (review_status IN ('proposed','approved','suspended','rejected'))
    )""")
    _page("external_ci_profiles")
    op.execute(f"""CREATE TABLE external_previews ({_BASE}
        connection UUID NOT NULL, request_id UUID NOT NULL,
        session_digest VARCHAR(64) NOT NULL, target_key VARCHAR(64) NOT NULL,
        grant_generation INTEGER NOT NULL, ci_profile UUID,
        preview_digest VARCHAR(64) NOT NULL, state TEXT NOT NULL,
        expires_at TIMESTAMPTZ NOT NULL,
        FOREIGN KEY (project_id,connection) REFERENCES external_connections(project_id,id),
        FOREIGN KEY (project_id,ci_profile) REFERENCES external_ci_profiles(project_id,id),
        UNIQUE (project_id,request_id),
        CHECK (state IN ('open','approved','invalidated','expired'))
    )""")
    _page("external_previews")
    op.execute(f"""CREATE TABLE external_approvals ({_BASE}
        preview UUID NOT NULL, auth_channel TEXT NOT NULL,
        session_digest VARCHAR(64) NOT NULL, consumed_at TIMESTAMPTZ,
        FOREIGN KEY (project_id,preview) REFERENCES external_previews(project_id,id),
        UNIQUE (project_id,preview),
        CHECK (auth_channel IN ('terminal','paired_browser'))
    )""")
    _page("external_approvals")
    op.execute(f"""CREATE TABLE external_attempts ({_BASE}
        approval UUID NOT NULL, preview UUID NOT NULL, connection UUID NOT NULL,
        operation TEXT NOT NULL, target_key TEXT NOT NULL, state TEXT NOT NULL,
        reconciliation TEXT NOT NULL, permit_digest VARCHAR(64),
        permit_nonce_digest VARCHAR(64), revision INTEGER NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        FOREIGN KEY (project_id,approval) REFERENCES external_approvals(project_id,id),
        FOREIGN KEY (project_id,preview) REFERENCES external_previews(project_id,id),
        FOREIGN KEY (project_id,connection) REFERENCES external_connections(project_id,id),
        UNIQUE (project_id,approval),
        CHECK (state IN ('admitted','dispatching','denied','cancelled_before_send',
                         'provider_rejection','json_rpc_error','tool_error',
                         'malformed_response','succeeded','delivery_unknown')),
        CHECK (reconciliation IN ('not_required','pending','confirmed_delivered',
                                  'confirmed_not_delivered','ambiguous')),
        CHECK (state = 'admitted' OR state = 'denied' OR permit_digest IS NOT NULL
               OR state = 'cancelled_before_send')
    )""")
    _page("external_attempts")
    op.execute(
        "CREATE INDEX ix_external_attempts_unresolved "
        f"ON external_attempts (project_id,state,updated_at) WHERE {_UNRESOLVED}"
    )
    op.execute(
        "CREATE UNIQUE INDEX ux_external_attempts_target "
        f"ON external_attempts (project_id,target_key) WHERE {_UNRESOLVED}"
    )
    op.execute(f"""CREATE TABLE external_observations ({_BASE}
        attempt UUID NOT NULL,
        FOREIGN KEY (project_id,attempt) REFERENCES external_attempts(project_id,id),
        UNIQUE (project_id,attempt)
    )""")
    _page("external_observations")
    op.execute(f"""CREATE TABLE external_reconciliations ({_BASE}
        attempt UUID NOT NULL, outcome TEXT NOT NULL,
        FOREIGN KEY (project_id,attempt) REFERENCES external_attempts(project_id,id),
        CHECK (outcome IN ('not_required','pending','confirmed_delivered',
                           'confirmed_not_delivered','ambiguous'))
    )""")
    _page("external_reconciliations")
    op.execute(
        "CREATE INDEX ix_external_reconciliations_attempt "
        "ON external_reconciliations (project_id,attempt,created_at)"
    )
    op.execute(f"""CREATE TABLE external_audit_events ({_BASE}
        action TEXT NOT NULL, decision TEXT NOT NULL, subject_id UUID,
        CHECK (decision IN ('allowed','denied','recorded'))
    )""")
    _page("external_audit_events")
    op.execute(
        "CREATE INDEX ix_external_audit_subject ON external_audit_events (project_id,subject_id)"
    )
    op.execute("""CREATE TABLE external_requests (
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
    for table in _TABLES:
        op.drop_table(table)
