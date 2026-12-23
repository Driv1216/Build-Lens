"""native traces."""

from alembic import op

revision = "0033_native_traces"
down_revision = "0032_learning_traces"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE native_traces (
        project_id UUID NOT NULL,
        id UUID NOT NULL,
        payload JSONB NOT NULL,
        fingerprint VARCHAR(64) NOT NULL,
        created_at TIMESTAMPTZ DEFAULT now() NOT NULL,
        source TEXT NOT NULL,
        operation TEXT NOT NULL,
        PRIMARY KEY (project_id, id),
        FOREIGN KEY (project_id) REFERENCES projects(id)
    )""")
    op.execute("""CREATE INDEX ix_native_traces_page
        ON native_traces (project_id, created_at, id)""")
    op.execute("""CREATE INDEX ix_native_traces_lookup
        ON native_traces (project_id, source, created_at)""")
    op.execute("""CREATE TABLE trace_anchors (
        project_id UUID NOT NULL,
        id UUID NOT NULL,
        payload JSONB NOT NULL,
        fingerprint VARCHAR(64) NOT NULL,
        created_at TIMESTAMPTZ DEFAULT now() NOT NULL,
        trace UUID NOT NULL,
        native TEXT NOT NULL,
        kind TEXT NOT NULL,
        PRIMARY KEY (project_id, id),
        FOREIGN KEY (project_id) REFERENCES projects(id),
        FOREIGN KEY (project_id, trace) REFERENCES native_traces(project_id, id)
    )""")
    op.execute("""CREATE INDEX ix_trace_anchors_page
        ON trace_anchors (project_id, created_at, id)""")
    op.execute("""CREATE INDEX ix_trace_anchors_lookup
        ON trace_anchors (project_id, native, kind, created_at)""")
    op.execute("""CREATE TABLE trace_pins (
        project_id UUID NOT NULL,
        id UUID NOT NULL,
        payload JSONB NOT NULL,
        fingerprint VARCHAR(64) NOT NULL,
        created_at TIMESTAMPTZ DEFAULT now() NOT NULL,
        trace UUID NOT NULL,
        reason TEXT NOT NULL,
        PRIMARY KEY (project_id, id),
        FOREIGN KEY (project_id) REFERENCES projects(id),
        FOREIGN KEY (project_id, trace) REFERENCES native_traces(project_id, id),
        UNIQUE (project_id, trace, reason)
    )""")
    op.execute("""CREATE INDEX ix_trace_pins_page
        ON trace_pins (project_id, created_at, id)""")
    op.execute("""CREATE INDEX ix_trace_pins_lookup
        ON trace_pins (project_id, trace, created_at)""")


def downgrade() -> None:
    op.execute("""LOCK TABLE trace_pins, trace_anchors, native_traces IN ACCESS EXCLUSIVE MODE""")
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM trace_pins)
            OR EXISTS (SELECT 1 FROM trace_anchors)
            OR EXISTS (SELECT 1 FROM native_traces) THEN
            RAISE EXCEPTION 'Refusing to discard retained evidence';
        END IF;
    END $$""")
    op.drop_table("trace_pins")
    op.drop_table("trace_anchors")
    op.drop_table("native_traces")
