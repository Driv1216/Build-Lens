# Storage and Retention

BuildLens retains evidence in PostgreSQL and private directories on disk. There is **no API route** and **no automatic or scheduled deletion**. Space reclamation happens only through the explicit CLI flow:

1. `buildlens storage report` (read-only)
2. `buildlens storage plan --older-than-days N` (writes only the append-only plan record)
3. Review the plan JSON and its `digest`
4. `buildlens db backup` (recommended before maintenance)
5. `buildlens storage apply <DIGEST> --confirm` (re-checks everything, takes a verified database backup, deletes in one atomic transaction, and records a tombstone)

## Back up first and disk-space behavior

Run `buildlens db backup` before running `storage apply`. In addition, `storage apply` creates and verifies a custom-format PostgreSQL dump (`pg_dump --format=custom`, verified with `pg_restore --list` and a full decompress read to `/dev/null`) before executing deletes, and records that backup's filename and SHA-256 in the tombstone.

Backups cover **PostgreSQL only**. They do not include external directories on disk (skill quarantine, Build workspace/runtime roots, lab root, or evaluation archives). Back those up separately if needed.

Deleting rows in PostgreSQL marks tuples reusable for future writes, but **may not return disk space to the operating system** without `VACUUM FULL` (which takes an `ACCESS EXCLUSIVE` lock and rewrites the table).

## What can be deleted (`retention.v1`)

Under a reviewed plan, `storage apply` can remove only:

- **Superseded, verified, unreferenced `flow_runs`** older than the cutoff (`completed_at < before`), together with their exclusively owned child tables deleted in foreign-key order:
  1. `flow_symbol_references`
  2. `flow_reference_indexes`
  3. `flow_nodes`
  4. `flow_edges`
  5. `flow_diagnostics`
  6. `flow_evidence_items`

  A flow run is eligible only when all of the following hold:
  - it is not the latest revision for its snapshot (`latest_revision`);
  - it completed strictly before the cutoff (`age`);
  - it has no hard foreign-key reference from any other table (including `flow_runs.captured_latest_revision`);
  - none of its id, `graph_digest`, `portable_digest`, or child digest values appear in any `SOFT` consumer table (canonical UUID, compact hex UUID, or 64-character hex digest);
  - its outcome is not `failed`, its snapshot is not `legacy_unverified`, none of its parent architecture/catalog/structural runs are quarantined, and all stored lineage digests and `structural_analysis_id` links match;
  - full integrity verification succeeds (`contract` digest, `input_authority_digest`, `SqlAlchemyFlowStore.integrity`, ordered `flow_diagnostics` digests, `portable_digest`, and the published `flow_reference_indexes` row plus every `flow_symbol_references` row — a **missing or damaged reference index blocks deletion**);
  - its row count and the plan total fit inside the batch limits (`MAX_ITEMS = 1000`, `MAX_ROWS = 500_000`).

- **Unused `embedding_vector_cache` entries** older than the cutoff (`created_at < before`), with no matching `(project_id, contract_digest, input_hash)` in `chunk_embeddings`, and no soft reference matching `input_hash`.
- **Stopped `background_workers` rows** where `stopped_at IS NOT NULL`, `max(stopped_at, seen_at) < before`, and no soft reference matching the worker `id`.

Additionally, if any `background_jobs` row is in state `blocked`, `ready`, or `running`, **nothing** is eligible for deletion (`background_jobs.unfinished`).

## What is never deleted

- Projects and snapshots (`project_versions`), including the latest snapshot of each project (`latest_snapshot`).
- Lineage runs: `structural_analyses`, `processing_runs`, `embedding_runs`, `semantic_catalog_runs`, `semantic_generation_runs`, `architecture_runs`, and `flow_evidence_runs`.
- Active or latest flow runs, failed or quarantined runs, integrity-failed runs, and runs with a missing or damaged flow reference index.
- Any evidence or run cited by a retained record: approvals, engineering plans and revisions, Builds, verifications, verification receipts, investigations, reviews and audit events, evaluations, experiments, frozen evaluation members/labels, memory entries, skill packages/links, trace pins/anchors/exports, observability exports, native tool receipts, and every other table classified under `SOFT`.
- `background_jobs` history, `background_job_dependencies`, and `background_job_events`.
- Conversations (`chats` and `chat_turns`). A person deletes these in the interface.
- Append-only retention ledger tables: `retention_plans` and `retention_tombstones` (triggers reject `UPDATE`, `DELETE`, and `TRUNCATE`; migration `0053_retention` downgrade also refuses if either table has rows).
- **Files on disk.** `storage report` measures regular files below known project/run keys in `skill_artifact_root` and `build_workspace_root` (without opening files or following symlinks, skipping `.env` and `.buildlens-eval`), and lists unmeasured private areas explicitly. `storage apply` never touches files.
- Anything unclassified by the schema guard.

## How to run it

All commands print JSON to stdout and write refusal codes to stderr with exit code `1`.

```bash
# 1. Inspect current usage and default 30-day reclaimable estimate (read-only).
buildlens storage report

# 2. Create and retain a plan for an explicit age cutoff (0 to 36500 days).
#    This writes only one row to retention_plans.
buildlens storage plan --older-than-days 30

# 3. Review the output JSON ("remove", "keep", and "digest").
#    Optionally create a standalone backup first:
buildlens db backup

# 4. Apply the exact reviewed digest. Without --confirm it refuses.
buildlens storage apply <64-hex-digest> --confirm \
  [--output-dir /path/to/backups] \
  [--pg-bin /path/to/pg/bin]
```

### Locking, atomicity, and re-runs

- `storage report` runs in a `REPEATABLE READ, READ ONLY` transaction.
- `storage plan` runs in a `REPEATABLE READ` transaction and inserts only into `retention_plans`.
- `storage apply` acquires transaction-scoped advisory locks matching `CrossProcessLock` names (`scan`, `structure`, `processing`, `catalog`, `architecture`, `flow_evidence`, `flow`, `embeddings`) and `LOCK TABLE ... IN SHARE ROW EXCLUSIVE MODE NOWAIT` across every classified table. Concurrent writers or jobs cause an immediate refusal (`STORAGE_BUSY`) rather than racing or blocking indefinitely.
- Inside that same transaction, `apply` re-runs the full schema guard, reference scan, SHA-256 table-state seal, and integrity checks for the plan's original `before` timestamp. If anything changed since `plan`, it refuses and rolls back.
- Child rows are deleted in bounded statements of at most 5,000 rows (`_CHUNK = 5000`). If any batch deletes an unexpected row count, or if the process is interrupted before commit, the whole transaction rolls back with no partial deletion and no tombstone.
- Re-running `storage apply` with the digest of an already-committed plan returns its existing tombstone without deleting anything again.

## Keep reasons

Items listed under `keep` carry one or more reasons:

| Reason | Meaning |
| --- | --- |
| `age` | Newer than or equal to the cutoff timestamp |
| `latest_revision` | Latest flow revision for its snapshot |
| `latest_snapshot` | Latest snapshot for its project |
| `lineage` | Upstream run or snapshot kept for lineage |
| `quarantined` | Run is marked quarantined |
| `unverified_or_failed` | Failed outcome, `legacy_unverified` snapshot, quarantined parent, or mismatched lineage digests/ids |
| `integrity_failed` | Stored digests, diagnostics, `input_authority_digest`, `portable_digest`, or `flow_reference_indexes`/`flow_symbol_references` failed verification or index is missing |
| `chunk_embeddings.input_hash` | Cache entry is still used by a retained `chunk_embeddings` row |
| `not_stopped_or_recent` | Worker has not stopped or was seen/stopped at or after the cutoff |
| `background_jobs.unfinished` | At least one job is `blocked`, `ready`, or `running` |
| `batch_limit` | Exceeds per-plan limits (`MAX_ITEMS = 1000` or `MAX_ROWS = 500_000`) |
| `flow_runs.captured_latest_revision` | Another flow run captured this run's revision |
| `<table>.<columns>` | Incoming foreign-key reference from `<table>` |
| `<table>` | Soft reference (UUID or 64-hex digest) found in a row of `<table>` |

## Refusal codes

| Code | Meaning |
| --- | --- |
| `CONFIRM_REQUIRED` | `--confirm` was omitted |
| `INVALID_RETENTION_AGE` | `--older-than-days` is outside `0..36500` |
| `UNKNOWN_PLAN` | No `retention_plans` row matches the digest, or its stored payload does not re-hash to the digest |
| `PLAN_CHANGED` | Database state, references, integrity checks, or cutoff evaluation changed since `plan` |
| `EMPTY_PLAN` | The reviewed plan has nothing in `remove` |
| `STORAGE_BUSY` | An advisory lock or table lock could not be acquired immediately (`NOWAIT`) |
| `ROW_COUNT_CHANGED` | A delete statement did not affect the expected number of rows (transaction rolled back) |
| `UNCLASSIFIED_TABLE` | A public table was added, removed, or uses unsupported flags (RLS, inheritance/partitioning, or rules) |
| `UNCLASSIFIED_SCHEMA` | Columns or foreign keys changed from the reviewed schema signature |
| `UNCLASSIFIED_TRIGGER` | A non-internal trigger exists on a deletable table |
| `UNCLASSIFIED_INCOMING_REFERENCE` | A foreign key targets a deletable child table, cache, or workers table |
| `UNCLASSIFIED_TARGET` | A plan item names a table outside the deletable allow-list |
| `STORAGE_CHECK_FAILED` | Unexpected database, OS, or data error during a CLI command |
| `PG_TOOLS_MISSING`, `BACKUP_FAILED`, `BACKUP_INCOMPLETE`, `DATABASE_UNREACHABLE`, `MIGRATIONS_NOT_INSTALLED` | Backup creation or verification failed before deletion started |

## Adding a table to the schema guard

`backend/src/buildlens/infrastructure/persistence/retention_graph.py` fails closed whenever a migration adds, removes, or alters tables, columns, foreign keys, or triggers on deletable tables.

1. Classify the new table in `retention_graph.py`:
   - `UPSTREAM`: upstream source/index/run evidence that cannot cite a derived flow model, cache entry, or worker (its concrete FK edges are still checked live).
   - `SOFT`: any table that may hold consumer references, UUIDs, digests, JSON envelopes, receipts, labels, approvals, logs, or audit data. All fields are scanned as JSON text.
   - `CHILDREN`: only for an exclusively owned child table of `flow_runs`, after reviewing deletion order, integrity verification, and triggers.
   - `LEDGER`: append-only retention metadata excluded from the mutable table-state seal.
2. Verify incoming foreign keys: any FK targeting `CHILDREN`, `embedding_vector_cache`, or `background_workers` (except the known `flow_symbol_references -> flow_reference_indexes` edge) raises `UNCLASSIFIED_INCOMING_REFERENCE`.
3. Verify project ownership: `Graph.owner(table)` follows FKs to `projects.id` or `project_id`. If the new table genuinely has no project owner (`NULL::uuid`), add it to the explicit allow-list in `backend/tests/integration/test_retention_graph.py`.
4. After reviewing the table, columns, and FK delete actions, update the expected SHA-256 signature in `classify()` in `backend/src/buildlens/infrastructure/persistence/retention_graph.py` (printed by `UNCLASSIFIED_SCHEMA: <digest>`).
5. Run the retention tests against the disposable test database:
   - `backend/tests/integration/test_retention_graph.py`
   - `backend/tests/integration/test_retention.py`

Never update the signature hash without reviewing what changed: it is the guard preventing a new foreign key or reference column from making deletion unsafe.
