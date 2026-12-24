"""Append-only retention plans and atomic deletion receipts."""

from alembic import op

revision = "0053_retention"
down_revision = "0052_incremental_evidence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE retention_plans (
        digest varchar(64) PRIMARY KEY CHECK (digest ~ '^[a-f0-9]{64}$'),
        payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
        created_at timestamptz NOT NULL DEFAULT now()
    )""")
    op.execute("""CREATE TABLE retention_tombstones (
        digest varchar(64) PRIMARY KEY REFERENCES retention_plans(digest),
        payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
        created_at timestamptz NOT NULL DEFAULT now()
    )""")
    op.execute("""CREATE FUNCTION retention_reject_change() RETURNS trigger LANGUAGE plpgsql
        AS $$ BEGIN RAISE EXCEPTION 'Retention ledger is append-only'; END $$""")
    for table in ("retention_plans", "retention_tombstones"):
        op.execute(f"""CREATE TRIGGER retention_immutable
            BEFORE UPDATE OR DELETE OR TRUNCATE ON {table}
            FOR EACH STATEMENT EXECUTE FUNCTION retention_reject_change()""")


def downgrade() -> None:
    op.execute("LOCK TABLE retention_plans, retention_tombstones IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT FROM retention_plans)
        OR EXISTS (SELECT FROM retention_tombstones) THEN
        RAISE EXCEPTION 'Refusing to discard retained evidence';
    END IF; END $$""")
    op.drop_table("retention_tombstones")
    op.drop_table("retention_plans")
    op.execute("DROP FUNCTION retention_reject_change()")
