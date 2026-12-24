"""One bulk insert for every store, with a statement count that depends only on the row count.

SQLAlchemy's ORM bulk insert starts a new statement whenever the set of non-null columns changes,
so a table with several optional columns degrades towards one statement per row. ``bulk_insert``
renders every named column, including NULLs, through a Core insert and therefore sends one
``executemany`` per batch.

Semantics callers can rely on:

* Rows are mappings keyed by mapped attribute name, exactly as for ``insert(Model)``.
* Every row must name the same columns; an accidental omission raises instead of silently storing a
  default for some rows. Columns named by no row keep their Python or server default.
* ``None`` in a JSON column is stored as JSON ``null``, as the ORM does for an explicit ``None``.
  Leave the column out of every row to store SQL NULL.
* Pending ORM objects are flushed first, so parent rows added to the session already exist.
  Self-referencing rows must be ordered parent first; rows are inserted in the given order.
* A large insert also refreshes the table's planner statistics (see ``refresh_statistics``).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from itertools import islice
from typing import Any

from sqlalchemy import Table, insert, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session

BATCH_ROWS = 1000
STATISTICS_ROWS = 1000


def refresh_statistics(session: Session, table: Table, rows: int) -> None:
    """Let the planner see a large insert as soon as it commits.

    Autovacuum may take a minute or more. Until then PostgreSQL plans for the old size of the
    table, and one search over a new run of 13,545 chunks took 4.2 s instead of 0.05 s. The
    statistics belong to the caller's transaction. ``SKIP_LOCKED`` never waits: a table another
    session is maintaining is left to autovacuum.
    """
    if rows >= STATISTICS_ROWS:
        name = session.connection().dialect.identifier_preparer.format_table(table)
        session.execute(text(f"ANALYZE (SKIP_LOCKED) {name}"))


def bulk_insert(
    session: Session,
    model: type[DeclarativeBase],
    rows: Iterable[Mapping[str, Any]],
    *,
    batch_size: int = BATCH_ROWS,
) -> int:
    """Insert ``rows`` into ``model``'s table and return how many were sent."""
    if batch_size < 1:
        raise ValueError("Bulk insert batch size must be positive.")
    source = iter(rows)
    batch = list(islice(source, batch_size))
    if not batch:
        return 0
    session.flush()
    mapper = inspect(model)
    table = mapper.local_table
    assert isinstance(table, Table)
    names = tuple(batch[0])
    columns = {}
    for name in names:
        if name not in mapper.column_attrs:
            raise ValueError(f"{model.__name__} has no mapped column {name!r}.")
        columns[name] = mapper.column_attrs[name].columns[0]
    expected = frozenset(names)
    defaulted = tuple(
        name
        for name, column in columns.items()
        if not column.nullable and (column.default is not None or column.server_default is not None)
    )
    renamed = {name: column.key for name, column in columns.items() if column.key != name}
    statement = insert(table)
    total = 0
    while batch:
        for row in batch:
            if row.keys() != expected:
                different = sorted(expected.symmetric_difference(row.keys()))
                raise ValueError(f"{model.__name__} bulk rows differ in columns {different}.")
            for name in defaulted:
                if row[name] is None:
                    raise ValueError(
                        f"{model.__name__}.{name} is None but has a default: "
                        "set the value or leave the column out of every row."
                    )
        parameters = (
            [{renamed.get(name, name): value for name, value in row.items()} for row in batch]
            if renamed
            else [dict(row) for row in batch]
        )
        session.execute(statement, parameters)
        total += len(batch)
        batch = list(islice(source, batch_size))
    refresh_statistics(session, table, total)
    return total
