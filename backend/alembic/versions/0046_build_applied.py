"""Terminal Build application, and measured shard time beside signed receipts.

An applied run no longer holds the project's single active Build slot. Receipt timing is a host
measurement used only to settle budgets, so it stays outside the signed payload. Older rows keep
NULL and are charged their declared allowance.
"""

from alembic import op

revision = "0046_build_applied"
down_revision = "0045_background_jobs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("ALTER TABLE build_verification_receipts ADD COLUMN elapsed_ms BIGINT")
    op.execute(
        "ALTER TABLE build_verification_receipts ADD CONSTRAINT "
        "ck_build_verification_receipts_elapsed CHECK (elapsed_ms IS NULL OR elapsed_ms >= 0)"
    )
    op.execute("DROP INDEX uq_build_active_project")
    op.execute(
        "CREATE UNIQUE INDEX uq_build_active_project ON build_runs (project_id) "
        "WHERE status NOT IN ('cancelled','applied')"
    )


def downgrade() -> None:
    op.execute("LOCK TABLE build_runs IN ACCESS EXCLUSIVE MODE")
    op.execute("LOCK TABLE build_verification_receipts IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM build_runs WHERE status = 'applied')
            OR EXISTS (SELECT 1 FROM build_events WHERE action = 'applied')
            OR EXISTS (SELECT 1 FROM build_verification_receipts WHERE elapsed_ms IS NOT NULL)
        THEN RAISE EXCEPTION 'Refusing to discard retained evidence';
    END IF; END $$""")
    op.execute("DROP INDEX uq_build_active_project")
    op.execute(
        "CREATE UNIQUE INDEX uq_build_active_project ON build_runs (project_id) "
        "WHERE status <> 'cancelled'"
    )
    op.execute(
        "ALTER TABLE build_verification_receipts "
        "DROP CONSTRAINT ck_build_verification_receipts_elapsed"
    )
    op.execute("ALTER TABLE build_verification_receipts DROP COLUMN elapsed_ms")
