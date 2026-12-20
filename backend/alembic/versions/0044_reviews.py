"""Milestone G Stage 37: semantic review and project enforcement.

Additive and project scoped (composite project foreign keys throughout). Frozen review runs
with their path manifest, review-local declarations and correspondences, findings with stable
cause fingerprints and cross-review history, immutable ``review-policy.v1`` revisions (at most
one active per project), scoped exceptions, commit-pinned publications, a durable audit and one
stored result per request and operation. Retained evidence blocks rollback.
"""

from alembic import op

revision = "0044_reviews"
down_revision = "0043_skills"
branch_labels = None
depends_on = None

_BASE = """
        project_id UUID NOT NULL REFERENCES projects(id),
        id UUID NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (project_id,id),
        payload JSONB NOT NULL, fingerprint VARCHAR(64) NOT NULL,"""
_CHILD = """
        project_id UUID NOT NULL REFERENCES projects(id),
        review_id UUID NOT NULL,
        payload JSONB NOT NULL, fingerprint VARCHAR(64) NOT NULL,
        FOREIGN KEY (project_id,review_id) REFERENCES review_runs(project_id,id),"""
_SHA64 = "'^[0-9a-f]{64}$'"
_TABLES = (
    "review_requests",
    "review_audit_events",
    "review_publications",
    "review_exceptions",
    "review_policies",
    "review_history",
    "review_findings",
    "review_matches",
    "review_declarations",
    "review_paths",
    "review_runs",
)


def _page(table: str) -> None:
    op.execute(f"CREATE INDEX ix_{table}_page ON {table} (project_id,created_at,id)")


def upgrade() -> None:
    op.execute(f"""CREATE TABLE review_runs ({_BASE}
        request_id UUID NOT NULL, origin TEXT NOT NULL, series TEXT, previous_review UUID,
        comparison_digest VARCHAR(64) NOT NULL, state TEXT NOT NULL, revision INTEGER NOT NULL,
        FOREIGN KEY (project_id,previous_review) REFERENCES review_runs(project_id,id),
        UNIQUE (project_id,request_id),
        CHECK (origin IN ('snapshots','build','patch','github_pr')),
        CHECK (state IN ('completed','partial','metadata_only','failed')),
        CHECK (comparison_digest ~ {_SHA64}),
        CHECK (previous_review IS NULL OR previous_review <> id),
        CHECK (revision >= 1)
    )""")
    _page("review_runs")
    op.execute(
        "CREATE INDEX ix_review_runs_series ON review_runs (project_id,series,created_at)"
    )
    op.execute(f"""CREATE TABLE review_paths ({_CHILD}
        ordinal INTEGER NOT NULL, path TEXT NOT NULL, status TEXT NOT NULL,
        PRIMARY KEY (project_id,review_id,ordinal),
        CHECK (ordinal >= 0),
        CHECK (status IN ('added','removed','modified','renamed','binary','generated',
                          'excluded','unavailable'))
    )""")
    op.execute(f"""CREATE TABLE review_declarations ({_CHILD}
        side TEXT NOT NULL, key VARCHAR(64) NOT NULL, path TEXT NOT NULL,
        PRIMARY KEY (project_id,review_id,side,key),
        CHECK (side IN ('base','head')),
        CHECK (key ~ {_SHA64})
    )""")
    op.execute(f"""CREATE TABLE review_matches ({_CHILD}
        ordinal INTEGER NOT NULL, kind TEXT NOT NULL,
        PRIMARY KEY (project_id,review_id,ordinal),
        CHECK (ordinal >= 0)
    )""")
    op.execute(f"""CREATE TABLE review_findings ({_BASE}
        review_id UUID NOT NULL, cause_fingerprint VARCHAR(64) NOT NULL, rule TEXT NOT NULL,
        evidence_class TEXT NOT NULL, severity TEXT NOT NULL,
        FOREIGN KEY (project_id,review_id) REFERENCES review_runs(project_id,id),
        UNIQUE (project_id,review_id,cause_fingerprint),
        CHECK (cause_fingerprint ~ {_SHA64}),
        CHECK (evidence_class IN ('demonstrated','supported_risk',
                                  'unresolved_or_conflicting','unsupported')),
        CHECK (severity IN ('critical','high','medium','low'))
    )""")
    _page("review_findings")
    op.execute(
        "CREATE INDEX ix_review_findings_cause "
        "ON review_findings (project_id,cause_fingerprint,created_at)"
    )
    op.execute(f"""CREATE TABLE review_history ({_CHILD}
        cause_fingerprint VARCHAR(64) NOT NULL, state TEXT NOT NULL,
        previous_review UUID, previous_finding UUID, finding UUID,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (project_id,review_id,cause_fingerprint),
        FOREIGN KEY (project_id,previous_review) REFERENCES review_runs(project_id,id),
        FOREIGN KEY (project_id,previous_finding) REFERENCES review_findings(project_id,id),
        FOREIGN KEY (project_id,finding) REFERENCES review_findings(project_id,id),
        CHECK (state IN ('open','recurring','resolved','unassessed')),
        CHECK (cause_fingerprint ~ {_SHA64})
    )""")
    op.execute(
        "CREATE INDEX ix_review_history_cause "
        "ON review_history (project_id,cause_fingerprint,created_at)"
    )
    op.execute(f"""CREATE TABLE review_policies ({_BASE}
        revision INTEGER NOT NULL, digest VARCHAR(64) NOT NULL, state TEXT NOT NULL,
        auth_channel TEXT NOT NULL, effective_at TIMESTAMPTZ NOT NULL,
        activated_at TIMESTAMPTZ, superseded_at TIMESTAMPTZ, record_revision INTEGER NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        UNIQUE (project_id,revision),
        UNIQUE (project_id,digest),
        CHECK (revision >= 1 AND record_revision >= 1),
        CHECK (digest ~ {_SHA64}),
        CHECK (state IN ('proposed','active','superseded')),
        CHECK (auth_channel IN ('terminal','paired_browser')),
        CHECK ((state = 'proposed') = (activated_at IS NULL)),
        CHECK ((state = 'superseded') = (superseded_at IS NOT NULL))
    )""")
    _page("review_policies")
    op.execute(
        "CREATE UNIQUE INDEX ux_review_policies_active "
        "ON review_policies (project_id) WHERE state = 'active'"
    )
    op.execute(f"""CREATE TABLE review_exceptions ({_BASE}
        policy UUID NOT NULL, cause_fingerprint VARCHAR(64) NOT NULL, rule TEXT NOT NULL,
        state TEXT NOT NULL, expires_at TIMESTAMPTZ NOT NULL, digest VARCHAR(64) NOT NULL,
        record_revision INTEGER NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        FOREIGN KEY (project_id,policy) REFERENCES review_policies(project_id,id),
        UNIQUE (project_id,digest),
        CHECK (state IN ('proposed','active','expired','revoked')),
        CHECK (cause_fingerprint ~ {_SHA64} AND digest ~ {_SHA64}),
        CHECK (expires_at > created_at),
        CHECK (record_revision >= 1)
    )""")
    _page("review_exceptions")
    op.execute(
        "CREATE INDEX ix_review_exceptions_policy "
        "ON review_exceptions (project_id,policy,state)"
    )
    op.execute(f"""CREATE TABLE review_publications ({_BASE}
        request_id UUID NOT NULL, review_id UUID NOT NULL, policy UUID NOT NULL,
        commit_sha VARCHAR(40) NOT NULL, state TEXT NOT NULL, external_attempt UUID,
        revision INTEGER NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        FOREIGN KEY (project_id,review_id) REFERENCES review_runs(project_id,id),
        FOREIGN KEY (project_id,policy) REFERENCES review_policies(project_id,id),
        UNIQUE (project_id,request_id),
        CHECK (commit_sha ~ '^[0-9a-f]{{40}}$'),
        CHECK (state IN ('previewed','published','published_stale','delivery_unknown',
                         'invalidated','failed')),
        CHECK (revision >= 1)
    )""")
    _page("review_publications")
    op.execute(
        "CREATE INDEX ix_review_publications_review "
        "ON review_publications (project_id,review_id,created_at)"
    )
    op.execute(f"""CREATE TABLE review_audit_events ({_BASE}
        action TEXT NOT NULL, decision TEXT NOT NULL, subject_id UUID,
        CHECK (decision IN ('allowed','denied','recorded'))
    )""")
    _page("review_audit_events")
    op.execute(
        "CREATE INDEX ix_review_audit_subject ON review_audit_events (project_id,subject_id)"
    )
    op.execute("""CREATE TABLE review_requests (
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
