# BuildLens Investigator

Investigator turns an explicit snapshot and a developer question into a retained, read-only investigation. The workspace at `/investigate` requests bounded slices automatically. Each slice admits up to three native actions and commits each observation separately. It pauses for each exact model request, an operator pause, or a terminal coverage or work boundary.

Stages 19–20 are implemented, locally verified and founder accepted as of **2026-12-06**. The [implementation report](STAGES19_20_IMPLEMENTATION_REPORT.md) records the accepted scope, verification receipts and remaining independent review and evaluation gates.

The question is a user observation. Native assessments establish only their closed proposition and scope. Attributed interpretations, contradictions, unresolved alternatives, and missing runtime observations remain separate. `run_test` remains unavailable; this milestone cannot produce runtime verification.

## Starting and reopening

The local database must include migration `0023_investigations`. From `backend`, apply the repository's normal migration command, `.venv/bin/alembic upgrade head`, using the intended configured database before starting the API. Implementation verification applied migrations only to disposable databases.

Choose a project, primary snapshot, optional same-project baseline, optional paths or identifiers, and a work profile. Selecting a larger profile is explicit; a run never escalates itself. Source bytes must still match the snapshot fingerprints. The Investigator cannot prepare or seal Impact inputs, modify target files, mine Git history, or execute repository code.

The project-scoped API starts at `/api/v1/projects/{project}/investigations`. `POST` creates an intent-bound idempotent run. `GET /{run}` reopens its checkpoint. `POST /{run}/slice` supplies `expected_checkpoint` and `request_id`. The workspace requests the next slice only while open and running. Closing the workspace aborts its request and prevents subsequent slices. Lease recovery conservatively charges unresolved work reservations.

CLI mutations use that same loopback API and worker pool:

```sh
buildlens investigate start PROJECT_UUID intent.json
buildlens investigate show PROJECT_UUID RUN_UUID
buildlens investigate run PROJECT_UUID RUN_UUID
buildlens investigate run PROJECT_UUID RUN_UUID --manual
buildlens investigate preview PROJECT_UUID RUN_UUID
buildlens investigate approve PROJECT_UUID RUN_UUID CHECKPOINT REQUEST_DIGEST
buildlens investigate control PROJECT_UUID RUN_UUID CHECKPOINT pause
buildlens investigate control PROJECT_UUID RUN_UUID CHECKPOINT resume
buildlens investigate control PROJECT_UUID RUN_UUID CHECKPOINT skip
buildlens investigate control PROJECT_UUID RUN_UUID CHECKPOINT cancel
buildlens investigate show PROJECT_UUID RUN_UUID --report
buildlens investigate evidence PROJECT_UUID RUN_UUID REFERENCE_ID
buildlens investigate handoff PROJECT_UUID RUN_UUID CHECKPOINT --finding FINDING_ID
```

Use `--api http://127.0.0.1:PORT/api/v1` for a different local API port. Redirects and environment proxies are disabled for this CLI surface.

An example intent:

```json
{
  "question": "Why does handler fail after the contract change?",
  "snapshot_id": "PRIMARY_SNAPSHOT_UUID",
  "baseline_id": "OPTIONAL_BASELINE_UUID",
  "locators": ["service.py"],
  "identifiers": ["handler"],
  "profile": "local",
  "model_opt_in": false
}
```

Omit `baseline_id` when no comparison is intended. UUID placeholders must be replaced with actual snapshot IDs.

## Profiles and admission

| Profile | Native attempts | Model attempts | Active seconds | Graph pages | Candidate edges | Retained edges | Store batches | Candidate and proof rows |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Local | 12 | 0 | 75 | 16 | 512 | 128 | 96 | 8,192 |
| Standard | 18 | 3 | 120 | 24 | 1,024 | 256 | 160 | 16,384 |
| Deeper | 36 | 5 | 240 | 48 | 2,048 | 512 | 320 | 32,768 |

These are version 1 ceilings, not promised action counts. Nested proof, authority, receipt, audit, hydration, and source work can stop a run earlier. Each run also bounds source reads to 8 MiB, its checkpoint projection to 512 KiB, selective captures to 64 KiB, each capture to 4 KiB, and each canonical model request to 32 KiB. Model output is configured to at most 2,000 tokens. A native child is additionally narrowed to at most 64 store batches, 4,096 rows, and 2 MiB of source reads, within the run's remaining allowance. A slice has a 20-second logical window, with checkpoint and deterministic finalization reservations. Approval waits do not consume active work.

Children share counters and can narrow allowances. A reservation is persisted before native work starts. Recovery charges its unresolved allowance conservatively. PostgreSQL statements receive the remaining deadline; bounded result windows fail before ORM hydration when saturated. Row counts measure application-visible work, not PostgreSQL internal scans. Scoped indexes and statement deadlines constrain that other boundary.

For native work, each database statement consumes a store batch. A fixed, bounded checkpoint or lease bookkeeping transaction consumes one store batch and its actual selected metadata rows. Claiming work prepays the physical-release transaction. Native allowances retain four batches and 64 rows for checkpointing and finalization; a run can therefore finish before its native-attempt ceiling. Returned receipt IDs and digests remain linked from the checkpoint even when a native result fails.

Indexed graph reads use strict compatible producer headers, identical active structural inputs, verified cited rows, and authority-bound ordinal keyset continuations. They qualify their evidence as scoped headers and referenced proofs; they do not certify whole-run freshness or repository-wide absence. Equivalent-but-reanalyzed inputs may need the explicit legacy native read. Full trace hydration remains unavailable to the metered Investigator adapter. The existing explicit Flow API and tool contract retain their native path.

Semantic search first bounds the eligible vector population and pins its IDs before the distance query. An unbounded eligible scope yields a coverage gap. All items admitted to reranking are charged. Optional local embedding or reranking models are not installed automatically; missing preparations or models stay visible.

## Model requests and cancellation

Set `model_opt_in` and select Standard or Deeper to permit previews. The API additionally requires `BUILDLENS_INVESTIGATION_GENERATION_ENABLED=true` and the existing semantic provider configuration. Previewing renders and screens the canonical request without sending it. Each approval binds the digest, checkpoint, authorities, policy, configuration, and expiry.

When a request would exceed 32 KiB, the oldest captured payloads are left out until it fits. Evidence IDs, receipts, digests, limits and hypotheses stay, and the request, the run and its report carry `CONTEXT_LIMITED`. The retained captures are not changed. If the request still does not fit, model reasoning ends and the local agenda finishes with stop reason `context_limited`. A ReAct transcript lists each evidence ID once, in the turn that added it.

The send transaction commits approval consumption and external-attempt admission together. Only the committed attempt mints an `OutboundGate` ticket, redeemable once against the exact bytes. Admission and ticket redemption do not establish delivery. Transport or publication failure can leave delivery unknown; the consumed approval is never automatically resent or moved to another provider.

Cancellation closes admission transactionally and fences later findings and reports. Cooperative signals also reach the owning worker. The physical worker slot remains occupied until its thread returns or supervised process reaping is observed. Diagnostic rows record physical return and elapsed overruns separately from the logical budget.

## Evidence and Plan handoff

The terminal report has a canonical integrity digest. Native receipts keep their historical serialization and digests. Evidence references retain native handles, source fingerprints and spans, or normalized recomputation requests. Selective screened excerpts and typed source witnesses bind to their producing receipt at checkpoint commit. Raw model exchanges, raw tool results, and live Git hunks are not retained.

`GET /{run}/evidence/{reference}` performs a separate, explicitly requested bounded inspection. It reports verification, capture integrity, availability, and dependent-finding qualification. An intact capture whose source cannot be replayed is **captured and unreverified**. It is not silently upgraded to current native evidence.

Select findings in a terminal workspace to hand them to Plan. The Plan records the report digest and selected conditional questions, independently reacquires native evidence, and retains its own obligations, checks, publication, and model approvals. Historical and semantic interpretations do not become Plan facts. Disclosure provenance follows the import; missing provenance or a local-only dependency blocks external disclosure.

## Evaluation and review status

The frozen corpus is `backend/tests/fixtures/investigations/corpus.json`. Synthetic source builders and separate scoring metadata live in `backend/scripts/investigation_evaluation.py`; case IDs and gold fields never enter runtime intents. Local integration tests compare the adaptive agenda with a recipe frozen before observations, using the same dispatcher, native rules, and work ceilings. Rename, constant-guard, and missing-producer transformations are separate regression checks.

The script supports `freeze`, `register`, `seal`, `blind`, and `score`. Registration binds all eight starting packets, provider configuration, policy, tools, work and model ceilings, and four ordinary-Ask reference cases. Sealing checks committed report and receipt digests, actual usage, provider admissions, and single-use grants. Blinding produces a separate private assignment key. Missing provider outcomes or judgments keep the live verdict inconclusive; observed safety failures remain failures. All eight pairs stay in the denominator.

For an explicitly selected experimental comparison arm, an intent may set `controller` to `react`, together with model opt-in. It selects one next typed probe from the compressed observation transcript per approved model turn. It uses the same native reducers, dispatcher, work ledger, and approval path. The default `agenda` controller selects and expands local probes deterministically and can admit model proposals.

Founder review and acceptance of the delivered Stages 19–20 scope were recorded on 2026-12-06. Reviewer sealing of the transformations and independent technical re-review remain open. The live-provider eight-case campaign requires separate authorization; the campaign and independent blind judgments have not run, so live quality remains inconclusive. Earlier Stage 16 C5 and historical quality and performance qualifications remain attached to their original records.
