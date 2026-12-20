"""Dedicated PostgreSQL saver sessions, bounded storage, and explicit schema upgrade."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

import psycopg
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.postgres.base import MIGRATIONS
from psycopg.rows import dict_row

from buildlens.domain.agent_runtime import RuntimeConflict
from buildlens.infrastructure.runtime_serde import MAX_PAYLOAD, RuntimeSerializer, shape

SCHEMA = "buildlens_graph"
SETUP_VERSION = 1
THREAD_BYTES = 32 * 1024**2
INVOCATION_RESERVE = 4 * 1024**2

# Counters include JSON checkpoints, metadata, blobs, pending writes, and subgraph namespaces.
# AFTER triggers account only for rows actually changed by an upsert.
QUOTA_SQL = """
CREATE TABLE IF NOT EXISTS runtime_schema_version (version integer PRIMARY KEY);
CREATE TABLE IF NOT EXISTS thread_storage (
 thread_id text PRIMARY KEY, project_id text NOT NULL, bytes bigint NOT NULL DEFAULT 0,
 allowance bigint NOT NULL, CHECK (bytes >= 0 AND bytes <= allowance));
CREATE OR REPLACE FUNCTION enforce_checkpoint_quota() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = buildlens_graph, pg_catalog AS $$
DECLARE target text; delta bigint; total bigint; maximum bigint;
BEGIN
 target := CASE WHEN TG_OP = 'DELETE' THEN OLD.thread_id ELSE NEW.thread_id END;
 delta := CASE WHEN TG_OP = 'DELETE' THEN -octet_length(row_to_json(OLD)::text)
               WHEN TG_OP = 'INSERT' THEN octet_length(row_to_json(NEW)::text)
               ELSE octet_length(row_to_json(NEW)::text) - octet_length(row_to_json(OLD)::text) END;
 UPDATE thread_storage SET bytes = bytes + delta WHERE thread_id = target
 RETURNING bytes, allowance INTO total, maximum;
 IF NOT FOUND OR total > maximum THEN RAISE EXCEPTION 'RUNTIME_CHECKPOINT_CAPACITY'; END IF;
 RETURN NULL;
END $$;
"""


class ScopedSaver(AsyncPostgresSaver):
    def __init__(self, conn: Any, thread: str) -> None:
        super().__init__(conn, serde=RuntimeSerializer())
        self.thread = thread

    def _scope(self, config: dict[str, Any]) -> None:
        if config.get("configurable", {}).get("thread_id") != self.thread:
            raise RuntimeConflict("RUNTIME_SAVER_SCOPE")

    async def aput(self, config: Any, checkpoint: Any, metadata: Any, new_versions: Any) -> Any:
        self._scope(config)
        shape(checkpoint)
        shape(metadata)
        import json

        # Primitive channels are stored directly as JSONB by the supported saver.
        if len(json.dumps(checkpoint, default=lambda _: None).encode()) > MAX_PAYLOAD:
            raise RuntimeConflict("RUNTIME_CHECKPOINT_SHAPE_LIMIT")
        return await super().aput(config, checkpoint, metadata, new_versions)

    async def aput_writes(
        self, config: Any, writes: Any, task_id: str, task_path: str = ""
    ) -> None:
        self._scope(config)
        writes = list(writes)
        shape(writes)
        await super().aput_writes(config, writes, task_id, task_path)

    async def aget_tuple(self, config: Any) -> Any:
        self._scope(config)
        result = await super().aget_tuple(config)
        if result is not None:
            import json

            if any(
                len(json.dumps(value, default=lambda _: None).encode()) > MAX_PAYLOAD
                for value in (result.checkpoint, result.metadata)
            ):
                raise RuntimeConflict("RUNTIME_CHECKPOINT_READ_LIMIT")
            shape(result.checkpoint)
            shape(result.metadata)
            shape(result.pending_writes)
        return result


async def connect(dsn: str) -> Any:
    return await psycopg.AsyncConnection.connect(
        dsn,
        autocommit=True,
        row_factory=dict_row,
        options=(
            "-c search_path=buildlens_graph,pg_catalog "
            "-c statement_timeout=10000 -c lock_timeout=1000"
        ),
    )


async def setup(dsn: str, runtime_role: str) -> None:
    """Operator-only versioned upgrade. Never run DDL on application startup."""
    from psycopg import sql

    async with await connect(dsn) as conn:
        await conn.execute("SELECT pg_advisory_lock(724013882)")
        await conn.execute("CREATE SCHEMA IF NOT EXISTS buildlens_graph")
        await conn.execute("REVOKE ALL ON SCHEMA buildlens_graph FROM PUBLIC")
        await AsyncPostgresSaver(conn, serde=RuntimeSerializer()).setup()
        await conn.execute(QUOTA_SQL)
        for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
            await conn.execute(
                sql.SQL("DROP TRIGGER IF EXISTS runtime_quota ON {} ").format(sql.Identifier(table))
            )
            await conn.execute(
                sql.SQL(
                    "CREATE TRIGGER runtime_quota AFTER INSERT OR UPDATE OR DELETE ON {} "
                    "FOR EACH ROW EXECUTE FUNCTION enforce_checkpoint_quota()"
                ).format(sql.Identifier(table))
            )
        await conn.execute(
            "INSERT INTO runtime_schema_version VALUES (%s) ON CONFLICT DO NOTHING",
            (SETUP_VERSION,),
        )
        role = sql.Identifier(runtime_role)
        await conn.execute(sql.SQL("GRANT USAGE ON SCHEMA buildlens_graph TO {}").format(role))
        for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
            await conn.execute(
                sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON {} TO {}").format(
                    sql.Identifier(table), role
                )
            )
        await conn.execute(
            sql.SQL(
                "GRANT SELECT ON thread_storage, runtime_schema_version, "
                "checkpoint_migrations TO {}"
            ).format(role)
        )
        await conn.execute("REVOKE ALL ON FUNCTION enforce_checkpoint_quota() FROM PUBLIC")


@asynccontextmanager
async def saver_session(dsn: str, thread: str) -> Any:
    # The lock and writes use this exact session. A lost session cannot keep writing.
    async with await connect(dsn) as conn:
        row = await (
            await conn.execute(
                "SELECT pg_try_advisory_lock(hashtextextended(%s, 724013883)) AS locked", (thread,)
            )
        ).fetchone()
        if not row["locked"]:
            raise RuntimeConflict("RUNTIME_DRIVER_BUSY")
        versions = await (
            await conn.execute("SELECT version FROM runtime_schema_version")
        ).fetchall()
        migrations = await (
            await conn.execute("SELECT max(v) AS v FROM checkpoint_migrations")
        ).fetchone()
        if versions != [{"version": SETUP_VERSION}] or migrations["v"] != len(MIGRATIONS) - 1:
            raise RuntimeConflict("RUNTIME_SCHEMA_UPGRADE_REQUIRED")
        yield ScopedSaver(conn, thread)


async def reserve(
    dsn: str, thread: str, project: str, *, install_limit: int, project_limit: int
) -> None:
    # Main application role owns registration. Saver role cannot grant itself storage.
    async with await connect(dsn) as conn:
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(724013884)")
            old = await (
                await conn.execute("SELECT * FROM thread_storage WHERE thread_id=%s", (thread,))
            ).fetchone()
            if old:
                if (
                    old["project_id"] != project
                    or old["allowance"] - old["bytes"] < INVOCATION_RESERVE
                ):
                    raise RuntimeConflict("RUNTIME_CHECKPOINT_CAPACITY")
                return
            usage = await (
                await conn.execute(
                    "SELECT coalesce(sum(allowance),0) AS total, "
                    "coalesce(sum(allowance) FILTER (WHERE project_id=%s),0) AS project "
                    "FROM thread_storage",
                    (project,),
                )
            ).fetchone()
            if (
                usage["total"] + THREAD_BYTES > install_limit
                or usage["project"] + THREAD_BYTES > project_limit
            ):
                raise RuntimeConflict("RUNTIME_CHECKPOINT_CAPACITY")
            await conn.execute(
                "INSERT INTO thread_storage(thread_id,project_id,allowance) VALUES (%s,%s,%s)",
                (thread, project, THREAD_BYTES),
            )
