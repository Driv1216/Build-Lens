"""Explicit retention. A bounded plan, its deletions and a tombstone form one atomic batch."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

from buildlens.core.config import Settings
from buildlens.domain.source import digest
from buildlens.infrastructure.database_admin import create_backup
from buildlens.infrastructure.persistence.retention_files import private_files
from buildlens.infrastructure.persistence.retention_graph import (
    CACHE,
    CHILDREN,
    TABLES,
    WORKERS,
    RetentionError,
    classify,
)
from buildlens.infrastructure.persistence.retention_inventory import Record, candidates, inventory
from buildlens.infrastructure.persistence.retention_schema import PLANS, TOMBSTONES

_CONTRACT = "retention.v1"
_LOCKS = (
    "scan",
    "structure",
    "processing",
    "catalog",
    "architecture",
    "flow_evidence",
    "flow",
    "embeddings",
)
_CHUNK = 5000


def _lock(db: Connection) -> None:
    # Transaction-scoped counterparts to LocalRuntime's CrossProcessLocks.
    for name in _LOCKS:
        if not db.scalar(
            text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key,0))"),
            {"key": f"buildlens.lock:{name}"},
        ):
            raise RetentionError("STORAGE_BUSY")
    tables = ",".join(f'public."{name}"' for name in sorted(TABLES))
    try:
        db.execute(text(f"LOCK TABLE {tables} IN SHARE ROW EXCLUSIVE MODE NOWAIT"))
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) == "55P03":
            raise RetentionError("STORAGE_BUSY") from None
        raise


def _review(db: Connection, cutoff: datetime) -> tuple[Record, list[Record]]:
    graph = classify(db)
    counts, state = inventory(db, graph)
    body = {
        "contract": _CONTRACT,
        "before": cutoff.isoformat(),
        "state": state,
        **candidates(db, graph, cutoff),
    }
    return body, counts


def _delete(db: Connection, item: Record) -> None:
    name = item["table"]
    if name == "flow_runs":
        for table in CHILDREN:
            remaining = item["counts"][table]
            while remaining:
                batch = min(remaining, _CHUNK)
                deleted = db.execute(
                    text(f"""
                    DELETE FROM {table} WHERE ctid IN
                    (SELECT ctid FROM {table} WHERE flow_run_id=:id LIMIT :batch)
                """),
                    {"id": item["id"], "batch": batch},
                )
                if deleted.rowcount != batch:
                    raise RetentionError("ROW_COUNT_CHANGED")
                remaining -= batch
        result = db.execute(text("DELETE FROM flow_runs WHERE id=:id"), item)
    elif name == CACHE:
        result = db.execute(
            text("""DELETE FROM embedding_vector_cache
            WHERE project_id=:project_id AND contract_digest=:contract_digest
            AND input_hash=:input_hash"""),
            item,
        )
    elif name == WORKERS:
        result = db.execute(text("DELETE FROM background_workers WHERE id=:id"), item)
    else:
        raise RetentionError("UNCLASSIFIED_TARGET")
    if result.rowcount != 1:
        raise RetentionError("ROW_COUNT_CHANGED")


class Retention:
    def __init__(self, engine: Engine, settings: Settings | None = None) -> None:
        self.engine = engine
        url = engine.url.render_as_string(hide_password=False)
        self.settings = (
            settings.model_copy(update={"database_url": url})
            if settings
            else Settings(database_url=url)
        )

    def report(self) -> Record:
        """Measure row storage in a read-only snapshot; count known private files separately."""
        with self.engine.begin() as db:
            db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            db.execute(text("SET LOCAL search_path = pg_catalog, public, pg_temp"))
            review, counts = _review(db, datetime.now(UTC) - timedelta(days=30))
            return {
                "inventory": counts,
                **review,
                "retained": "All records outside remove are retained, including job history, "
                "receipts, approvals, evaluation and audit records.",
                "private_files": private_files(db, self.settings),
                "unmeasured_private_areas": [
                    "Build runtime and unattributed workspace files",
                    "unattributed skill quarantine files",
                    "lab root",
                    "evaluation archives",
                    "shared embedding and reranking caches",
                    "backups",
                ],
            }

    def plan(self, older_than_days: int) -> Record:
        if not 0 <= older_than_days <= 36500:
            raise RetentionError("INVALID_RETENTION_AGE")
        with self.engine.begin() as db:
            db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
            db.execute(text("SET LOCAL search_path = pg_catalog, public, pg_temp"))
            body, _ = _review(db, datetime.now(UTC) - timedelta(days=older_than_days))
            key = digest(body)
            db.execute(PLANS.insert().values(digest=key, payload=body))
            return {"digest": key, **body}

    def apply(
        self, key: str, *, confirm: bool, output_dir: Path | None = None, pg_bin: Path | None = None
    ) -> Record:
        if confirm is not True:
            raise RetentionError("CONFIRM_REQUIRED")
        with self.engine.begin() as db:
            db.execute(text("SET LOCAL search_path = pg_catalog, public, pg_temp"))
            _lock(db)
            stored = db.scalar(
                PLANS.select().with_only_columns(PLANS.c.payload).where(PLANS.c.digest == key)
            )
            if stored is None or digest(stored) != key:
                raise RetentionError("UNKNOWN_PLAN")
            receipt: Record | None = db.scalar(
                TOMBSTONES.select()
                .with_only_columns(TOMBSTONES.c.payload)
                .where(TOMBSTONES.c.digest == key)
            )
            if receipt is not None:
                return receipt
            body, _ = _review(db, datetime.fromisoformat(stored["before"]))
            if digest(body) != key or body != stored:
                raise RetentionError("PLAN_CHANGED")
            if not body["remove"]:
                raise RetentionError("EMPTY_PLAN")
            backup = create_backup(self.settings, output_dir, pg_bin)
            for item in body["remove"]:
                _delete(db, item)
            receipt = {
                "digest": key,
                "removed": body["remove"],
                "rows": body["reclaimable_rows"],
                "at": datetime.now(UTC).isoformat(),
                "backup_sha256": backup.sha256,
                "backup_file": backup.path.name,
            }
            db.execute(TOMBSTONES.insert().values(digest=key, payload=receipt))
            return receipt


__all__ = ["Retention", "RetentionError"]
