"""The database meter sends limits as bound parameters and still bounds rows and time."""

from collections.abc import Iterator
from time import monotonic
from typing import Any

import pytest
from sqlalchemy import Engine, event, text

from buildlens.application.tools import ToolError, Work, active_work
from buildlens.application.work_ledger import Ledger
from buildlens.infrastructure.persistence import work_meter

pytestmark = pytest.mark.integration


@pytest.fixture
def sent(pg_engine: Engine) -> Iterator[list[tuple[str, Any]]]:
    work_meter.install(pg_engine)
    statements: list[tuple[str, Any]] = []

    def record(_: Any, __: Any, statement: str, parameters: Any, ___: Any, ____: bool) -> None:
        statements.append((statement, parameters))

    event.listen(pg_engine, "after_cursor_execute", record)
    work = Work(monotonic() + 3, ledger=Ledger({"rows": 10, "store_batches": 20}))
    token = active_work.set(work)
    try:
        yield statements
    finally:
        active_work.reset(token)


def test_limits_are_bound_and_applied(pg_engine: Engine, sent: list[tuple[str, Any]]) -> None:
    with pg_engine.begin() as connection:
        rows = connection.execute(
            text("SELECT n, 'a%b' AS literal FROM generate_series(1, :top) AS n"), {"top": 5}
        ).all()
        assert [tuple(row) for row in rows] == [(n, "a%b") for n in range(1, 6)]
        statement, parameters = sent[-1]
        assert statement.endswith("LIMIT %(native_row_cap)s")
        assert parameters["native_row_cap"] == 10

        limits = connection.execute(
            text("SELECT current_setting('statement_timeout'), current_setting('lock_timeout')")
        ).one()
        assert limits[1] == "500ms"
        assert limits[0].endswith("ms") and 0 < int(limits[0][:-2]) <= 3000

        positional = connection.exec_driver_sql("SELECT %s::int AS n", (7,)).scalar_one()
        assert positional == 7
        assert sent[-1][0].endswith("LIMIT %s") and sent[-1][1] == (7, 4)
        assert connection.exec_driver_sql("SELECT 1 AS n").scalar_one() == 1


def test_a_saturated_row_window_fails_closed(
    pg_engine: Engine, sent: list[tuple[str, Any]]
) -> None:
    with (
        pytest.raises(ToolError) as failure,
        pg_engine.begin() as connection,
    ):
        connection.execute(text("SELECT n FROM generate_series(1, 11) AS n"))
    assert failure.value.code == "WORK_LIMIT_ROWS"


def test_the_statement_timeout_is_enforced(pg_engine: Engine, sent: list[tuple[str, Any]]) -> None:
    active_work.set(Work(monotonic() + 0.3, ledger=Ledger({"rows": 10, "store_batches": 20})))
    with pytest.raises(Exception, match="statement timeout"), pg_engine.begin() as connection:
        connection.execute(text("SELECT pg_sleep(5) IS NULL AS slept"))
