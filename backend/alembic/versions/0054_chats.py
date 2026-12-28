"""Saved conversations: what the operator typed, and which stored record each message started."""

from alembic import op

revision = "0054_chats"
down_revision = "0053_retention"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE chats (
        project_id uuid NOT NULL REFERENCES projects(id),
        id uuid NOT NULL,
        title text NOT NULL CHECK (char_length(title) BETWEEN 1 AND 200),
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY (project_id, id)
    )""")
    op.execute("CREATE INDEX ix_chats_recent ON chats (project_id, updated_at DESC, id)")
    op.execute("""CREATE TABLE chat_turns (
        project_id uuid NOT NULL,
        chat_id uuid NOT NULL,
        position integer NOT NULL CHECK (position BETWEEN 1 AND 200),
        id uuid NOT NULL,
        message text NOT NULL CHECK (char_length(message) BETWEEN 1 AND 32768),
        mode text NOT NULL,
        kind text NOT NULL,
        record text CHECK (char_length(record) BETWEEN 1 AND 128),
        detail jsonb CHECK (jsonb_typeof(detail) = 'object'),
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY (project_id, chat_id, position),
        CONSTRAINT uq_chat_turns_id UNIQUE (project_id, chat_id, id),
        CONSTRAINT fk_chat_turns_chat FOREIGN KEY (project_id, chat_id)
            REFERENCES chats(project_id, id) ON DELETE CASCADE
    )""")


def downgrade() -> None:
    op.execute("LOCK TABLE chats IN ACCESS EXCLUSIVE MODE")
    op.execute("""DO $$ BEGIN IF EXISTS (SELECT FROM chats) THEN
        RAISE EXCEPTION 'Refusing to discard saved conversations';
    END IF; END $$""")
    op.drop_table("chat_turns")
    op.drop_table("chats")
