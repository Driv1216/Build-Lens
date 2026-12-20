"""Native ownership, driver generations and journal identities for production graphs."""

import sqlalchemy as sa

from alembic import op

revision = "0028_agent_runtime"
down_revision = "0027_build_agent_returns"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
CREATE TABLE runtime_workflows (
	project_id UUID NOT NULL, 
	id UUID NOT NULL, 
	thread_id VARCHAR(64) NOT NULL, 
	state JSONB NOT NULL, 
	state_digest VARCHAR(64) NOT NULL, 
	created_request UUID NOT NULL, 
	created_digest VARCHAR(64) NOT NULL, 
	collected BOOLEAN DEFAULT false NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	PRIMARY KEY (project_id, id), 
	FOREIGN KEY(project_id) REFERENCES projects (id), 
	UNIQUE (thread_id)
)

""")
    op.execute("""
CREATE TABLE runtime_intents (
	project_id UUID NOT NULL, 
	workflow_id UUID NOT NULL, 
	request_id UUID NOT NULL, 
	command_digest VARCHAR(64) NOT NULL, 
	result JSONB, 
	PRIMARY KEY (project_id, workflow_id, request_id), 
	FOREIGN KEY(project_id, workflow_id) REFERENCES runtime_workflows (project_id, id)
)

""")
    op.execute("""
CREATE TABLE runtime_effects (
	project_id UUID NOT NULL, 
	workflow_id UUID NOT NULL, 
	id UUID NOT NULL, 
	step BIGINT NOT NULL, 
	driver BIGINT NOT NULL, 
	inputs JSONB NOT NULL, 
	input_digest VARCHAR(64) NOT NULL, 
	status VARCHAR(32) NOT NULL, 
	result JSONB, 
	result_digest VARCHAR(64), 
	PRIMARY KEY (project_id, workflow_id, id), 
	FOREIGN KEY(project_id, workflow_id) REFERENCES runtime_workflows (project_id, id)
)

""")
    op.execute("""
CREATE TABLE runtime_decisions (
	project_id UUID NOT NULL, 
	workflow_id UUID NOT NULL, 
	id UUID NOT NULL, 
	payload JSONB NOT NULL, 
	payload_digest VARCHAR(64) NOT NULL, 
	consumed_by UUID, 
	PRIMARY KEY (project_id, workflow_id, id), 
	FOREIGN KEY(project_id, workflow_id) REFERENCES runtime_workflows (project_id, id)
)

""")
    op.execute("""
CREATE TABLE runtime_events (
	project_id UUID NOT NULL, 
	workflow_id UUID NOT NULL, 
	cursor BIGINT NOT NULL, 
	payload JSONB NOT NULL, 
	PRIMARY KEY (project_id, workflow_id, cursor), 
	FOREIGN KEY(project_id, workflow_id) REFERENCES runtime_workflows (project_id, id)
)

""")
    op.create_index(
        "uq_runtime_effect_step",
        "runtime_effects",
        ["project_id", "workflow_id", "step"],
        unique=True,
    )
    op.create_index(
        "uq_runtime_creation_request",
        "runtime_workflows",
        ["project_id", "created_request"],
        unique=True,
    )


def downgrade() -> None:
    if op.get_bind().execute(sa.text("SELECT 1 FROM runtime_workflows LIMIT 1")).first():
        raise RuntimeError("Export runtime authority and graph history before downgrade")
    op.drop_table("runtime_events")
    op.drop_table("runtime_decisions")
    op.drop_table("runtime_effects")
    op.drop_table("runtime_intents")
    op.drop_table("runtime_workflows")
