import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Engine, text

# Register every Table-based schema module exactly as alembic/env.py does, so the
# comparison does not depend on another import having loaded them first.
from buildlens.infrastructure.persistence import (  # noqa: F401
    agent_runtime,
    build_agent,
    build_intelligence,
    build_verification,
    builds,
    external_schema,
    knowledge_schema,
    media_schema,
    observability_schema,
    reviews_schema,
    skills_schema,
)
from buildlens.infrastructure.persistence.models import Base

pytestmark = pytest.mark.integration


def test_migrated_schema_matches_metadata(pg_engine: Engine) -> None:
    with pg_engine.connect() as connection:
        differences = compare_metadata(MigrationContext.configure(connection), Base.metadata)
        extension = connection.execute(
            text(
                "SELECT e.extversion, n.nspname FROM pg_extension e "
                "JOIN pg_namespace n ON n.oid=e.extnamespace WHERE e.extname='vector'"
            )
        ).one()
    assert differences == [], repr(differences)
    assert extension == ("0.8.6", "public")
