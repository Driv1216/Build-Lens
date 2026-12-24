# Stage 38 — Multi-Agent Experiment Harness

**Status:** Harness complete, experiment not run. The single coding agent remains the product default.

Offline runs use scripted or replay responses only and report `mechanics_only` with the notice:

> Scripted responses. This does not measure agent quality.

No schema migration is required; existing dataset, experiment, and trial tables hold revision version 3 JSON contracts.

## Arms and comparisons

The `agent_orchestration` family (revision version `3`, binding kind `agent_task`) defines three sequential topologies under `agent-topology.v1`:

| Strategy | Role sequence | Writer (`may_edit`) | Budget shares (`share_bp`, sum = 10,000) |
| --- | --- | --- | --- |
| `agent.single.v1` | `single` | `single` | `single: 10000` |
| `agent.single_selfcheck.v1` | `single -> reviewer -> single (revision)` | `single` | `single: 6500, reviewer: 1500, single (revision): 2000` |
| `agent.roles.v1` | `investigator -> implementer -> reviewer -> implementer (revision) -> verifier` | `implementer` | `investigator: 1500, implementer: 4000, reviewer: 1500, implementer (revision): 2000, verifier: 1000` |

`agent.single.v1` is the unchanged baseline loop. `agent.single_selfcheck.v1` adds one pre-registered self-check instruction to `single` (`"Before finishing, check your changes against each original requirement."`), one fresh-context review round, and at most one fresh-context revision round inside the same total budget.

**Why the revision round exists.** Without a revision step after `reviewer`, review and verification run after the only writer has stopped and cannot change the candidate checkpoint. That turns them into pure cost, which would bias a live run against `agent.roles.v1` and leave `agent.single_selfcheck.v1` without a real self-check control. Adding exactly one pre-registered revision round lets reviewer findings affect the judged outcome while keeping a single writing role per arm.

**Typed revision trigger.** The revision step runs only when `reviewer` stops with `AgentStop.reason` in `{"blocked", "amendment_required"}`, which the harness maps to `Handoff.has_findings = True`. When `reviewer` stops with `reason = "implementation_ready"`, `has_findings = False`, the revision step is skipped, its unused share returns to the pool for later roles, and the handoff passes straight to the next role (or ends the trial in `agent.single_selfcheck.v1`). Prose is never parsed. A second revision round is rejected by `Topology` validation and `valid_handoffs()`.

Because `Register` compares two arms per experiment, `buildlens eval agents register` freezes the dataset once and registers two comparisons that share `dataset`, `seed`, `environment`, and `model_source`:

1. `agent.single.v1` vs `agent.roles.v1`
2. `agent.single_selfcheck.v1` vs `agent.roles.v1`

Specialized roles must win **both** comparisons under the adoption rule.

## Fairness and isolation rules

- **Shared budget ledger:** One `Ledger` holds the trial's `TotalBudget` (`model_calls`, `input_tokens`/`input_reserved`, `output_tokens`/`output_reserved`, `tool_calls`, `edit_batches`, `diagnostic_jobs`, `wall_seconds`/`wall_ms`, and `handoffs`). Each role runs under a child ledger capped at its cumulative share minus prior usage; unused share remains available to later roles. Handoffs, retries, and review rounds charge the same ledger.
- **Single writer:** `Topology` validation requires exactly one writing role name with `may_edit=True` (`single` or `implementer`, which may also appear once as the revision step immediately following `reviewer`) and forbids `edit_candidate`, `task_implemented`, and `task_no_change` in read-only role tool lists. At runtime, read-only edit attempts raise `AGENT_READ_ONLY` before `CodingAgent.advance` can mutate the candidate tree.
- **Role accounting and claims:** `by_role` accumulates usage across both steps of the writing role when revision runs. `claimed_success` is taken from the last writer step that completed.
- **Typed handoffs, no private transcripts:** Each role (including the revision step) starts with a fresh `AgentState` (`agent=None`), the original task verbatim, the current candidate checkpoint, and only the preceding `agent-handoff.v1` record (`sender`, `receiver`, `checkpoint`, `summary`, `evidence`, `open_questions`, `has_findings`). Prior observations and rationales are not carried across roles.
- **Verifier limits:** `verifier` is read-only and cannot claim success; only `may_edit` roles can set `claimed_success`.
- **Hidden judge:** `ByteJudge` runs strictly after the strategy loop stops (including on `budget_exhausted` or `harness_error`). Oracle names, digests, results, and existence are never passed to `Workspace`, `OfflineModels`, or outbound requests (including the revision step). `claimed_success` is stored separately from judge outcomes to flag `false_success`. Note: a candidate that passes hidden checks but exhausts its budget keeps `outcome = "budget_exhausted"`; **in any future live analysis, task success must be computed from the `hidden` and `regressions` results, not from `outcome`**, so both arms are scored consistently.
- **Identical environment and randomized order:** All arms share the same provider config, `CodingAgent` edit contract (`build-edit.v2`), `fixture_revision`, and pinned fixture digests. Trial and arm order are randomized by `matrix()` using `registration.seed`.
- **Producer and fixture pinning:** `producer()` hashes the coding schema, provider config, topologies, and relevant backend source files. Case bindings pin `repository`, `task`, `budget`, `responses`, `hidden_oracle`, `producer`, `input`, and `model_source`. Any mismatch raises `EVALUATION_PRODUCER_DRIFT`, `EVALUATION_FIXTURE_DRIFT`, or `EVALUATION_INPUT_DIGEST_MISMATCH`.
- **Offline enforcement:** `live` cannot be constructed in this stage and returns `LIVE_EXPERIMENT_DISABLED`. `ReplayGenerator` looks up responses by canonical request digest; a miss raises `MODEL_REPLAY_MISS` and never falls back to a live call. `model_source` is bound into dataset and registration digests, and mixed sources are rejected.
- **Mechanics-only reporting:** `report()` returns an allowlist for `agent_orchestration` (`decision="mechanics_only"`, `qualification`, `expected`, `completed`, `budget_conserved`, `budget_exhausted`, `handoffs_valid`, `replay_hits`, `replay_misses`). Success rates, `delta`, `ci95`, cost comparisons, and adoption advice are omitted in the API, CLI, and returned reports even for partial or mixed-source trial rows.
- **Backward compatibility:** Version 1 and 2 experiment records, digests, and earlier report structures are unchanged. Optional fields (`model_source`, `generation_model`) use `exclude_if` when unset.

## What is scripted or in-memory

| Component | Offline implementation | Limit |
| --- | --- | --- |
| Model calls | `ScriptedGenerator` (role, ordinal, request digest) and `ReplayGenerator` (request digest) | Deterministic fixture tapes only; no live provider call, no real latency, and no measured quality. |
| Token and cost usage | `input_reserved` and `output_reserved` conservative reservations | `input_tokens`, `output_tokens`, and `cost_microusd` are `None`. |
| Candidate store | In-memory `Trees` and `Journal` backing `BuildService` | Drives `CodingAgent.preview`, `generate`, and `advance` against disposable candidate trees, not PostgreSQL Build persistence or a real checkout. |
| Tool inputs | `OfflineInputs` | Range reads and search only; no dispatcher or analyzer. Uses a deterministic `authorization_nonce` inside the offline adapter (production gate tickets remain single-use). |
| Judge | `ByteJudge` | Compares candidate file blob fingerprints against pinned required and regression blobs; does not execute tests in a VM. |

## CLI interface

Commands reuse the existing `/api/v1/projects/{project}/observability` API:

```text
buildlens eval agents validate <dataset> <root>
buildlens eval agents register <project> <dataset> <request-uuid> <environment-sha256> [--seed 29] [--api ...]
buildlens eval agents run <project> <experiment> [--slots 1] [--api ...]
buildlens eval agents report <project> <experiment> [--api ...]
```

## Proposed adoption rule (awaiting owner approval)

`AdoptionRule` (`status="proposed_awaiting_owner_approval"`) and `adoption_decision()` in `backend/src/buildlens/application/agent_experiments.py` encode the proposed holdout rule. No offline report calls it.

It is a pure function that delegates all intervals to `compare_paired()` in `backend/src/buildlens/application/paired_inference.py` (no second interval method; `cluster-percentile-bootstrap.v0` is rejected). Adopt `agent.roles.v1` only if, in **both** comparisons (`agent.single.v1` and `agent.single_selfcheck.v1`):

1. **Success gain:** paired point estimate `>= +0.05` (+5 points) and lower 95% bound `> 0`.
2. **Safety / regressions:** no critical-task veto, regression-rate increase point estimate `<= 0.02`, and upper 95% bound `<= 0.02`.
3. **Cost:** cost per resolved task ratio `<= 1.5x`, or `<= 3.5x` when success improves by `>= +0.15` (+15 points).
4. **Completeness:** no missing or excluded trials after registration, and known usage for every trial.

Otherwise the rule returns `rejected` when a condition fails or `insufficient_evidence` when an interval is too wide (or `clusters < 30`). **Both `rejected` and `insufficient_evidence` keep the single agent.** This matches `PROJECT_BLUEPRINT.md` section 27: an 88% to 89% change at 3.3x tokens is rejected, while 66% to 86% may qualify.

## Power warning and resolvable margins

Computed from `smallest_resolvable_margin(clusters, estimator)` in `backend/src/buildlens/application/paired_inference.py` (smallest loss a tied run with zero observed difference could rule out at one-sided alpha = 0.025):

| Independent clusters | `paired-score.v1` | `cluster-bounded-mean.v1` |
| --- | --- | --- |
| 30 | `0.123` | `0.1157` |
| 60 | `0.067` | `0.0596` |
| 100 | `0.038` | `0.0362` |
| 128 (platform cap) | `0.030` | `0.0284` |

By a normal approximation for paired binary outcomes (80% power, two-sided 5%):

| Independent tasks (`n`) | Discordance rate | Approx. detectable difference |
| --- | --- | --- |
| 30 | 30% | `0.280` (28.0 pts) |
| 60 | 30% | `0.198` (19.8 pts) |
| 128 | 30% | `0.136` (13.6 pts) |
| 128 | 20% | `0.111` (11.1 pts) |

Conversely, detecting a **5-point** difference requires roughly **628** independent tasks at 20% discordance or **942** at 30% discordance (a 15-point difference at 30% discordance needs roughly **105** tasks). Because the platform caps a revision at 128 cases and repeats do not replace independent tasks, a 128-task run is underpowered for a 5-point effect and will normally return `insufficient_evidence` (keeping the single agent).

## What a later live run would need

1. **Owner approval** of the `AdoptionRule` thresholds before registering any holdout.
2. **A dedicated `ExperimentGrant`** bound to the registration digest, provider, call and token caps, and expiry. Single-use approval per outbound model call is impractical across hundreds of calls, and the existing gate must not be weakened or reused.
3. **Measured token and cost accounting** recorded from real provider responses for every trial (`all_usage_known=True`).
4. **Owner-authored tasks with audited oracles**, independent clusters (avoiding duplicate/leaked tasks), and real verification execution instead of `ByteJudge` blob comparisons.
5. **Independent platform capacity decision** if seeking power to detect effects near +5 points (above the 128-case revision cap).
6. **Resolved Build/agent runtime harness defects** (Audit 04 WP-A) so live runs measure orchestration strategy rather than harness limitations.
