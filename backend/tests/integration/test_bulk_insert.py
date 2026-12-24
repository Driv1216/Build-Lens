"""The shared bulk insert: same rows as the ORM, bounded statements, no silent defaults."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import Engine, String, event, func, insert, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from buildlens.infrastructure.persistence.bulk import STATISTICS_ROWS, bulk_insert

pytestmark = pytest.mark.integration


class _Base(DeclarativeBase):
    pass


class _Row(_Base):
    __tablename__ = "bulk_rows"
    id: Mapped[int] = mapped_column(primary_key=True)
    parent: Mapped[str | None] = mapped_column(String(20))
    second: Mapped[int | None]
    data: Mapped[dict[str, object] | None] = mapped_column(JSONB)
    renamed: Mapped[str | None] = mapped_column("stored_name", String(20))
    state: Mapped[str] = mapped_column(String(20), server_default="new")
    mode: Mapped[str] = mapped_column(String(20), default="python-default")


def _rows(count: int) -> list[dict[str, Any]]:
    # Every row has a different set of non-null columns from its neighbours.
    return [
        {
            "id": index,
            "parent": f"p{index}" if index % 2 else None,
            "second": index if index % 3 else None,
            "data": {"n": index} if index % 5 else None,
            "renamed": f"r{index}" if index % 7 else None,
        }
        for index in range(count)
    ]


@pytest.fixture
def session(pg_engine: Engine) -> Iterator[Session]:
    _Base.metadata.create_all(pg_engine)
    with Session(pg_engine) as value:
        yield value
        value.rollback()


def _stored(session: Session) -> list[tuple[Any, ...]]:
    statement = text(
        "SELECT id, parent, second, data::text, stored_name, state, mode FROM bulk_rows ORDER BY id"
    )
    return [tuple(row) for row in session.execute(statement)]


def test_rows_equal_the_orm_insert_with_one_statement_per_batch(session: Session) -> None:
    rows = _rows(250)
    session.execute(insert(_Row), rows)
    expected = _stored(session)
    session.execute(text("DELETE FROM bulk_rows"))

    statements: list[str] = []
    connection = session.connection()
    event.listen(connection, "before_cursor_execute", lambda *a: statements.append(a[2]))
    assert bulk_insert(session, _Row, iter(rows), batch_size=100) == 250
    assert len([value for value in statements if value.startswith("INSERT")]) == 3
    assert _stored(session) == expected
    assert expected[0][3] == "null"  # an explicit None in a JSON column is JSON null, as before
    assert expected[0][5:] == ("new", "python-default")


def test_empty_input_sends_nothing(session: Session) -> None:
    assert bulk_insert(session, _Row, []) == 0
    assert session.scalar(select(func.count()).select_from(_Row)) == 0


def test_pending_objects_are_flushed_first(session: Session) -> None:
    session.add(_Row(id=1000))
    bulk_insert(session, _Row, [{"id": 1}])
    assert [row[0] for row in _stored(session)] == [1, 1000]


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        ([{"id": 1, "parent": "x"}, {"id": 2}], "differ in columns"),
        ([{"id": 1, "nope": 1}], "no mapped column 'nope'"),
        ([{"id": 1, "state": None}], "state is None but has a default"),
    ],
)
def test_ambiguous_rows_are_refused(
    session: Session, rows: list[dict[str, Any]], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        bulk_insert(session, _Row, rows)


def test_batch_size_must_be_positive(session: Session) -> None:
    with pytest.raises(ValueError, match="positive"):
        bulk_insert(session, _Row, [{"id": 1}], batch_size=0)


def test_a_large_insert_is_visible_to_the_planner_at_commit_and_never_waits(
    pg_engine: Engine, session: Session
) -> None:
    def expected_rows(name: str) -> float:
        with pg_engine.connect() as connection:
            value = connection.scalar(
                text("SELECT reltuples FROM pg_class WHERE relname=:name"), {"name": name}
            )
        assert value is not None
        return float(value)

    before = expected_rows("bulk_rows")
    bulk_insert(session, _Row, _rows(STATISTICS_ROWS - 1))
    session.commit()
    assert expected_rows("bulk_rows") == before  # small inserts are left to autovacuum
    session.execute(text("TRUNCATE bulk_rows"))
    session.commit()

    with pg_engine.begin() as other:  # another session is maintaining the table
        other.execute(text("LOCK TABLE bulk_rows IN SHARE UPDATE EXCLUSIVE MODE"))
        session.execute(text("SET LOCAL lock_timeout = '1s'"))
        bulk_insert(session, _Row, _rows(STATISTICS_ROWS))
        session.commit()
    session.execute(text("TRUNCATE bulk_rows"))
    session.commit()

    bulk_insert(session, _Row, _rows(STATISTICS_ROWS))
    session.commit()
    assert expected_rows("bulk_rows") == STATISTICS_ROWS
