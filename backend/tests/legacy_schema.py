"""Seed records on an old schema with current services, before a real upgrade.

Current analysis and processing code writes two things later migrations add. The column is added
only while seeding. Lexical documents are skipped, because migration 0048 derives them itself.
"""

from collections.abc import Callable

import pytest
from sqlalchemy import Engine, text


def seed_legacy_schema(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """Start seeding. Call the result just before the upgrade to restore the real old schema."""
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE structural_analyses ADD COLUMN coverage JSONB"))
    writer = "buildlens.infrastructure.persistence.processing.write_documents"
    monkeypatch.setattr(writer, lambda *_: None)

    def finish() -> None:
        monkeypatch.undo()
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE structural_analyses DROP COLUMN coverage"))

    return finish
