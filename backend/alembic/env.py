from logging.config import fileConfig

from sqlalchemy import engine_from_config, pool

from alembic import context
from buildlens.core.config import get_settings
from buildlens.infrastructure.persistence import agent_runtime as runtime_records
from buildlens.infrastructure.persistence import build_agent as agent_records
from buildlens.infrastructure.persistence import build_intelligence as candidate_records
from buildlens.infrastructure.persistence import build_verification as verification_records
from buildlens.infrastructure.persistence import (
    chats_schema,
    external_schema,
    jobs_schema,
    knowledge_schema,
    media_schema,
    observability_schema,
    retention_schema,
    reviews_schema,
    routing_schema,
    skills_schema,
)
from buildlens.infrastructure.persistence.builds import EVENTS, RUNS
from buildlens.infrastructure.persistence.models import Base

config = context.config
# ConfigParser interpolates "%", which URL-encoded passwords contain.
config.set_main_option("sqlalchemy.url", get_settings().database_url.replace("%", "%%"))

if config.config_file_name is not None:
    # Migrations also run inside a BuildLens process, whose own loggers must keep working.
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata
assert observability_schema.TRACES.metadata is target_metadata
assert knowledge_schema.MANIFESTS.metadata is target_metadata
assert RUNS.metadata is target_metadata and EVENTS.metadata is target_metadata
assert verification_records.SESSIONS.metadata is target_metadata
assert candidate_records.FACTS.metadata is target_metadata
assert agent_records.RETURNS.metadata is target_metadata
assert runtime_records.RUNS.metadata is target_metadata
assert media_schema.GROUPS.metadata is target_metadata
assert external_schema.ATTEMPTS.metadata is target_metadata
assert skills_schema.RUNS.metadata is target_metadata
assert reviews_schema.RUNS.metadata is target_metadata
assert jobs_schema.JOBS.metadata is target_metadata
assert retention_schema.PLANS.metadata is target_metadata
assert routing_schema.CATALOGS.metadata is target_metadata
assert chats_schema.CHATS.metadata is target_metadata


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
