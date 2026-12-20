"""Project-scoped knowledge foundation."""

import sqlalchemy as sa

from alembic import op

revision = "0029_knowledge_foundation"
down_revision = "0028_agent_runtime"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE knowledge_references (
    project_id UUID NOT NULL,
    id UUID NOT NULL,
    payload JSONB NOT NULL,
    fingerprint VARCHAR(64) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    kind TEXT NOT NULL,
    native_key TEXT NOT NULL,
    PRIMARY KEY (project_id, id),
    FOREIGN KEY(project_id) REFERENCES projects (id)
)""")
    op.execute(
        """CREATE INDEX ix_knowledge_native
        ON knowledge_references (project_id, kind, native_key)"""
    )
    op.execute(
        """CREATE INDEX ix_knowledge_references_page
        ON knowledge_references (project_id, created_at, id)"""
    )
    op.execute("""CREATE TABLE engineering_claims (
    project_id UUID NOT NULL,
    id UUID NOT NULL,
    payload JSONB NOT NULL,
    fingerprint VARCHAR(64) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    subject TEXT NOT NULL,
    origin TEXT NOT NULL,
    PRIMARY KEY (project_id, id),
    FOREIGN KEY(project_id) REFERENCES projects (id)
)""")
    op.execute("""CREATE INDEX ix_claim_subject ON engineering_claims (project_id, subject)""")
    op.execute(
        """CREATE INDEX ix_engineering_claims_page
        ON engineering_claims (project_id, created_at, id)"""
    )
    op.execute("""CREATE TABLE claim_assessments (
    project_id UUID NOT NULL,
    id UUID NOT NULL,
    payload JSONB NOT NULL,
    fingerprint VARCHAR(64) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    claim UUID NOT NULL,
    PRIMARY KEY (project_id, id),
    FOREIGN KEY(project_id, claim) REFERENCES engineering_claims (project_id, id),
    FOREIGN KEY(project_id) REFERENCES projects (id)
)""")
    op.execute(
        """CREATE INDEX ix_assessment_head ON claim_assessments (project_id, claim, created_at)"""
    )
    op.execute(
        """CREATE INDEX ix_claim_assessments_page
        ON claim_assessments (project_id, created_at, id)"""
    )
    op.execute("""CREATE TABLE claim_evidence_links (
    project_id UUID NOT NULL,
    id UUID NOT NULL,
    payload JSONB NOT NULL,
    fingerprint VARCHAR(64) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    assessment UUID NOT NULL,
    reference UUID NOT NULL,
    role TEXT NOT NULL,
    PRIMARY KEY (project_id, id),
    FOREIGN KEY(project_id, assessment) REFERENCES claim_assessments (project_id, id),
    FOREIGN KEY(project_id, reference) REFERENCES knowledge_references (project_id, id),
    FOREIGN KEY(project_id) REFERENCES projects (id)
)""")
    op.execute(
        """CREATE INDEX ix_claim_evidence_links_page
        ON claim_evidence_links (project_id, created_at, id)"""
    )
    op.execute("""CREATE TABLE claim_relations (
    project_id UUID NOT NULL,
    id UUID NOT NULL,
    payload JSONB NOT NULL,
    fingerprint VARCHAR(64) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    ancestor UUID NOT NULL,
    child UUID NOT NULL,
    PRIMARY KEY (project_id, id),
    FOREIGN KEY(project_id, ancestor) REFERENCES engineering_claims (project_id, id),
    FOREIGN KEY(project_id, child) REFERENCES engineering_claims (project_id, id),
    FOREIGN KEY(project_id) REFERENCES projects (id)
)""")
    op.execute(
        """CREATE INDEX ix_claim_relations_page ON claim_relations (project_id, created_at, id)"""
    )
    op.execute("""CREATE TABLE knowledge_dependencies (
    project_id UUID NOT NULL,
    id UUID NOT NULL,
    payload JSONB NOT NULL,
    fingerprint VARCHAR(64) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    consumer UUID NOT NULL,
    dependency TEXT NOT NULL,
    PRIMARY KEY (project_id, id),
    FOREIGN KEY(project_id) REFERENCES projects (id)
)""")
    op.execute(
        """CREATE INDEX ix_dependency_forward ON knowledge_dependencies (project_id, consumer)"""
    )
    op.execute(
        """CREATE INDEX ix_dependency_reverse ON knowledge_dependencies (project_id, dependency)"""
    )
    op.execute(
        """CREATE INDEX ix_knowledge_dependencies_page
        ON knowledge_dependencies (project_id, created_at, id)"""
    )
    op.execute("""CREATE TABLE knowledge_generation_attempts (
    project_id UUID NOT NULL,
    id UUID NOT NULL,
    payload JSONB NOT NULL,
    fingerprint VARCHAR(64) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    phase TEXT NOT NULL,
    PRIMARY KEY (project_id, id),
    FOREIGN KEY(project_id) REFERENCES projects (id)
)""")
    op.execute(
        """CREATE INDEX ix_knowledge_generation_attempts_page
        ON knowledge_generation_attempts (project_id, created_at, id)"""
    )


def downgrade() -> None:
    for name in [
        "knowledge_generation_attempts",
        "knowledge_dependencies",
        "claim_relations",
        "claim_evidence_links",
        "claim_assessments",
        "engineering_claims",
        "knowledge_references",
    ]:
        if op.get_bind().scalar(sa.text(f"SELECT EXISTS (SELECT FROM {name} LIMIT 1)")):
            raise RuntimeError("Retained knowledge requires export before downgrade")
        op.drop_table(name)
