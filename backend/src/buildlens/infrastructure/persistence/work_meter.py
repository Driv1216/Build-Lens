"""Meter database work for an explicitly bounded native invocation only.

PostgreSQL internal scans are bounded by input scope/indexes and statement timeouts;
client-visible candidate/proof rows and batches are counted separately. A saturated
row window fails closed before SQLAlchemy can hydrate it. Limits travel as bound parameters;
only the statement SQLAlchemy compiled is composed into text.
"""

from collections.abc import Mapping
from contextvars import ContextVar
from typing import Any

from sqlalchemy import Engine, event

from buildlens.application.tools import ToolError, active_work

control_rows: ContextVar[dict[str, int] | None] = ContextVar(
    "investigation_control_rows", default=None
)


_SETTINGS = "SELECT set_config('statement_timeout', %s, true), set_config('lock_timeout', %s, true)"


def _capped(statement: str, parameters: Any, cap: int) -> tuple[str, Any]:
    """Wrap one compiled SELECT with a bound row window, in the statement's parameter style."""
    named = isinstance(parameters, Mapping)
    marker = "%(native_row_cap)s" if named else "%s"
    bound = {**parameters, "native_row_cap": cap} if named else (*(parameters or ()), cap)
    return f"SELECT * FROM ({statement.rstrip(';')}) AS native_metered LIMIT {marker}", bound


def install(engine: Engine) -> None:
    if getattr(engine, "_buildlens_meter", False):
        return
    engine._buildlens_meter = True

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def before(
        connection: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> tuple[str, Any]:
        work = active_work.get()
        if work is None or work.ledger is None:
            return statement, parameters
        work.charge(store_batches=1)
        milliseconds = max(1, int(work.remaining() * 1000))
        cursor.execute(_SETTINGS, (f"{milliseconds}ms", f"{min(500, milliseconds)}ms"))
        if statement.lstrip().upper().startswith("SELECT"):
            available = work.ledger.remaining("rows")
            if available < 2:
                raise ToolError("WORK_LIMIT_ROWS")
            reservation = work.ledger.reserve(rows=available)
            context._native_reservation = reservation
            context._native_cap = available
            return _capped(statement, parameters, available)
        return statement, parameters

    @event.listens_for(engine, "after_cursor_execute")
    def after(
        connection: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        tally = control_rows.get()
        if (
            tally is not None
            and active_work.get() is None
            and statement.lstrip().upper().startswith("SELECT")
        ):
            if cursor.rowcount < 0:
                raise ToolError("CONTROL_ROW_ACCOUNTING_UNAVAILABLE")
            tally["rows"] += cursor.rowcount
        reservation = getattr(context, "_native_reservation", None)
        if reservation is not None:
            count = cursor.rowcount
            if count < 0 or count >= context._native_cap:
                raise ToolError("WORK_LIMIT_ROWS")
            reservation.settle({"rows": count})
