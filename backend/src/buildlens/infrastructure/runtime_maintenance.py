"""Whole-thread retention only after native terminal disposition has settled."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from buildlens.infrastructure.persistence.agent_runtime import WorkflowStore
from buildlens.infrastructure.runtime_checkpoints import connect, saver_session


async def maintenance(
    store: WorkflowStore,
    owner_dsn: str,
    saver_dsn: str,
    project: UUID,
    *,
    days: int = 7,
    collect: bool = False,
) -> dict[str, object]:
    import asyncio

    from buildlens.domain.agent_runtime import Workflow

    cutoff = datetime.now(UTC) - timedelta(days=days)
    states = await asyncio.to_thread(store.list_runs, project)
    usage: list[dict[str, object]] = []
    collected: list[str] = []
    async with await connect(owner_dsn) as conn:
        for state in states:
            thread = await asyncio.to_thread(store.thread, state)
            row = await (
                await conn.execute(
                    "SELECT bytes, allowance FROM thread_storage WHERE thread_id=%s", (thread,)
                )
            ).fetchone()
            eligible = (
                state.status in {"complete", "cancelled"}
                and state.terminal_at is not None
                and state.terminal_at < cutoff
                and not state.collected
                and not await asyncio.to_thread(store.unsettled, state)
            )
            usage.append(
                {
                    "workflow": str(state.id),
                    "bytes": row["bytes"] if row else 0,
                    "reserved_bytes": row["allowance"] if row else 0,
                    "eligible": eligible,
                    "status": state.status,
                }
            )
            if not collect or not eligible:
                continue
            async with saver_session(saver_dsn, thread) as saver:
                latest = await asyncio.to_thread(store.get, project, state.id)
                if latest != state or await asyncio.to_thread(store.unsettled, latest):
                    continue
                await saver.adelete_thread(thread)
                await conn.execute(
                    "DELETE FROM thread_storage WHERE thread_id=%s AND bytes=0", (thread,)
                )

                def mark(state: Workflow = state) -> None:
                    with store.sessions.begin() as session:
                        locked = Workflow.model_validate(
                            store._row(session, project, state.id, True)["state"]
                        )
                        if locked == state:
                            store._write(
                                session, locked, collected=True, phase="graph_history_collected"
                            )

                await asyncio.to_thread(mark)
                collected.append(str(state.id))
    return {"project": str(project), "history_days": days, "threads": usage, "collected": collected}
