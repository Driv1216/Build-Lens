# Milestone E — Observability, LangSmith Integration & Evaluation Platform

**Status · COMPLETE by owner direction (2026-12-19).** Work stopped at the delivered and
verified scope below. The owner requested closure with remaining/deferred items explicitly
preserved. This status carries no claim of live-provider quality, native VM qualification,
or independent sign-off.

## Delivered

- **Stage 29 — Native Trace Model (`0033_native_traces`).** Append-only native trace capture,
  runtime episode persistence, protected shutdown ordering (`AsyncExitStack` inside `finally`),
  and observability API/CLI surfaces.
- **Stage 30 — LangSmith Integration (`0036_observability_exports`).** Opt-in LangSmith export
  controls (disabled by default), unknown-delivery tracking, and strict JSON-type-aware
  recursive reconciliation equality.
- **Stage 31 — Full Evaluation Platform (`0034_evaluation_foundation`,
  `0035_failure_intelligence`, `0037_evaluation_members`).** Retained-evidence evaluation
  workflows, case provenance indexing independently of display names, failure intelligence,
  and regression-promotion scoring (with physical-stop / reservation-transition completeness
  checks preserved). Fresh execution currently covers local retrieval, ranking and context;
  other capabilities use retained evidence and existing scoring adapters.

The workspaces are `/runs`, `/evaluations` and `/failures`
([Observatory.tsx](../frontend/src/components/Observatory.tsx)). Backend routes expose 7
`/observability/...` paths with distinct GET and POST OpenAPI operation IDs. Migrations
`0033`–`0037` were exercised on a disposable PostgreSQL 16.15 + `pgvector` 0.8.6 container
(`buildlens-disposable-pg16-verify`, stopped and removed after verification). The configured
project database was left unchanged.

## Checks completed

- **Live PostgreSQL 16.15 + `pgvector` 0.8.6:**
  - Milestone E integration tests (`test_observability_platform.py`,
    `test_runtime_episode_journal.py`): **12 passed**, 1 Starlette deprecation warning (10.54s).
  - Migration scenarios (`0033`–`0037`): **4/4 passed** — fresh → `0037`, empty downgrade
    `0037 → 0032 → 0037`, populated `0032 → 0037` preserving project, and retained-evidence
    downgrade refusal (`"Refusing to discard retained evidence"`).
- **Backend unit, API & static checks:**
  - `PYTHONPATH=src .venv/bin/pytest tests/unit -q --tb=short`: **643 passed**, 1 Starlette
    deprecation warning (18.34s), including `test_lab_runtime.py:509` after adding the narrow
    `LANGGRAPH_RUNTIME_MODULES` exception.
  - `pytest tests/api`: **6/6 passed**; focused Milestone E + shutdown unit suite: **38/38 passed**.
  - `.venv/bin/ruff check src tests alembic`: **0 errors** (`All checks passed!`).
  - `.venv/bin/mypy`: **0 errors** (`Success: no issues found in 463 source files`).
  - OpenAPI generation (`-W error::UserWarning`): **0 warnings**, 212 paths, 7 `/observability/...`.
  - Python 3.11 `py_compile`: **71/71 files**, 0 errors.
- **Frontend:** `npm run lint`, `npm run build` and `npm test` (**21/21 files, 76/76 tests**)
  passed.
- **Environment cleanup:** Moved 41 stale iCloud conflict copies under
  `backend/.venv/lib/python3.14/site-packages/buildlens/` and `_editable_impl_buildlens 2.pth`
  out of `site-packages` into a scratch backup.

## Remaining work & preserved qualifications

1. **Three pre-existing integration failures on Docker PG16** (left untouched during closure;
   4 affected tests passed, 3 VM-gated tests skipped):
   - `test_build_workflow.py:242-245` asserts `alembic_version == "0032_learning_traces"` after
     upgrading to `head` (now `"0037_evaluation_members"`).
   - `test_agent_runtime.py:78-79` expects `RuntimeConflict`, while `WorkflowStore._row` raises
     `ToolError("RUNTIME_NOT_FOUND", "unavailable")`.
   - `test_agent_runtime.py:227-229` creates `runtime_test_<hex>` without a password, failing
     `scram-sha-256` auth on Docker PG16 (assumes `trust` auth).
2. **Environment hygiene:** `PYTHONPATH=src` remains required while `backend/.venv` resides
   inside iCloud-synced `~/Desktop` because macOS/iCloud re-applies `UF_HIDDEN` (`0x8000`) to
   `_editable_impl_buildlens.pth`, which Python 3.14's `site.addpackage()` skips. Recreating
   `.venv` outside iCloud Drive is the permanent fix. A byte-identical iCloud duplicate
   `backend/src/buildlens/application/flow_trace 2.py` also remains untouched.
3. **Unrun / deferred checks:** Live-provider and real-model quality evaluations, live LangSmith
   export delivery, native VM tests (`BUILDLENS_TEST_NATIVE_RUNTIME`), and a browser smoke test
   for `/runs`, `/evaluations` and `/failures` were not executed.

Earlier milestone qualifications remain tracked in [CURRENT_STATE.md](../CURRENT_STATE.md).
