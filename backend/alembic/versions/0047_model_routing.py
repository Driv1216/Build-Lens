"""Stage 34 model routing: catalog revisions, policies, decisions, attestations and usage.

Additive. Catalog revisions, attestations and the Ask route are installation wide; policies,
evidence and task decisions belong to a project. Approvals keep their route inside their own
payloads, so no existing table changes. Retained evidence blocks rollback.
"""

from alembic import op

revision = "0047_model_routing"
down_revision = "0046_build_applied"
branch_labels = None
depends_on = None

_RECORD = """
        id UUID PRIMARY KEY,
        created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
        payload JSONB NOT NULL,
        fingerprint VARCHAR(64) NOT NULL CHECK (fingerprint ~ '^[0-9a-f]{64}$'),"""
_SHA64 = "'^[0-9a-f]{64}$'"
_TABLES = (
    "routing_usage",
    "routing_decisions",
    "routing_evidence",
    "model_attestations",
    "routing_policies",
    "model_catalog_revisions",
)


def upgrade() -> None:
    op.execute(f"""CREATE TABLE model_catalog_revisions ({_RECORD}
        revision INTEGER NOT NULL UNIQUE CHECK (revision >= 1),
        digest VARCHAR(64) NOT NULL UNIQUE CHECK (digest ~ {_SHA64}),
        author TEXT NOT NULL
    )""")
    op.execute(f"""CREATE TABLE routing_policies ({_RECORD}
        project_id UUID NOT NULL REFERENCES projects(id),
        revision INTEGER NOT NULL CHECK (revision >= 1),
        catalog_id UUID NOT NULL REFERENCES model_catalog_revisions(id),
        digest VARCHAR(64) NOT NULL CHECK (digest ~ {_SHA64}),
        state TEXT NOT NULL CHECK (state IN ('active','shadow','superseded')),
        UNIQUE (project_id,revision)
    )""")
    for state in ("active", "shadow"):
        op.execute(
            f"CREATE UNIQUE INDEX ux_routing_policies_{state} "
            f"ON routing_policies (project_id) WHERE state = '{state}'"
        )
    op.execute(f"""CREATE TABLE model_attestations ({_RECORD}
        model_key TEXT NOT NULL,
        catalog_id UUID NOT NULL REFERENCES model_catalog_revisions(id),
        weights_digest TEXT NOT NULL,
        revoked_at TIMESTAMPTZ
    )""")
    op.execute(
        "CREATE INDEX ix_model_attestations_catalog ON model_attestations (catalog_id,model_key)"
    )
    op.execute(f"""CREATE TABLE routing_evidence ({_RECORD}
        project_id UUID NOT NULL REFERENCES projects(id),
        model_key TEXT NOT NULL,
        task TEXT NOT NULL,
        contract_digest VARCHAR(64) NOT NULL CHECK (contract_digest ~ {_SHA64}),
        experiment_id UUID NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('qualified','failed')),
        FOREIGN KEY (project_id,experiment_id) REFERENCES evaluation_experiments(project_id,id),
        UNIQUE (project_id,experiment_id)
    )""")
    op.execute(f"""CREATE TABLE routing_decisions ({_RECORD}
        project_id UUID REFERENCES projects(id),
        task TEXT NOT NULL,
        selected TEXT,
        catalog_digest VARCHAR(64) NOT NULL CHECK (catalog_digest ~ {_SHA64}),
        policy_digest VARCHAR(64),
        config_digest VARCHAR(64),
        subject UUID,
        shadow_of UUID REFERENCES routing_decisions(id),
        CHECK (project_id IS NOT NULL OR task = 'ask'),
        CHECK ((selected IS NULL) = (config_digest IS NULL)),
        CHECK (shadow_of IS NULL OR shadow_of <> id)
    )""")
    op.execute(
        "CREATE INDEX ix_routing_decisions_task ON routing_decisions (project_id,task,created_at)"
    )
    op.execute("CREATE INDEX ix_routing_decisions_subject ON routing_decisions (subject)")
    op.execute("CREATE INDEX ix_routing_decisions_shadow ON routing_decisions (shadow_of)")
    op.execute(f"""CREATE TABLE routing_usage ({_RECORD}
        decision_id UUID NOT NULL REFERENCES routing_decisions(id),
        outcome TEXT NOT NULL
    )""")
    op.execute("CREATE INDEX ix_routing_usage_decision ON routing_usage (decision_id)")


def downgrade() -> None:
    for table in _TABLES:
        op.execute(f"LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE")
    for table in _TABLES:
        op.execute(f"""DO $$ BEGIN IF EXISTS (SELECT 1 FROM {table}) THEN
            RAISE EXCEPTION 'Refusing to discard retained evidence';
        END IF; END $$""")
    for table in _TABLES:
        op.drop_table(table)
