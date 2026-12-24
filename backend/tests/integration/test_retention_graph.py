import pytest
from sqlalchemy import Engine

from buildlens.infrastructure.persistence.retention_graph import classify


@pytest.mark.integration
def test_all_migrated_tables_columns_and_foreign_keys_are_classified(pg_engine: Engine) -> None:
    with pg_engine.connect() as db:
        graph = classify(db)
        for table in graph.columns:
            if graph.owner(table)[0] == "NULL::uuid":
                assert table in {
                    "alembic_version",
                    "background_workers",
                    "job_classes",
                    "model_attestations",
                    "model_catalog_revisions",
                    "retention_plans",
                    "retention_tombstones",
                }
