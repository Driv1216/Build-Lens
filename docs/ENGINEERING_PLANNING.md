# Engineering Planning and Native Tools

Stages 17 and 18 add a local, snapshot-bound plan workbench at `/plan`, FastAPI and Typer surfaces, and a reusable tool dispatcher. Preparing a plan provides a repository evidence brief before any provider request. A structured draft can be supplied locally with `buildlens plan draft`, the draft JSON control, or a configured provider. The default is local evidence preparation with provider generation disabled.

## Operate a plan

1. Select a project and snapshot. Enter an objective and optionally add explicit requirements, constraints, paths, and symbols. In the form, enter one requirement or constraint per line. Prefix it with a family and a vertical bar, such as `api | Preserve existing clients`.
2. Prepare evidence. Inspect native relationships, findings, source identity, tool receipts, and limitations. Use the selected snapshot’s existing upstream evidence or prepare it through the established workbenches.
3. Supply a draft or preview the configured provider’s exact canonical package. `BUILDLENS_PLAN_GENERATION_ENABLED=true` opts the backend into planning generation. It uses the selected semantic provider configuration and the independent planning budget. Preview and explicit confirmation are still required per request. There is one possible supplemental evidence pass and one possible second provider call.
4. Review any proposed Stage 16 hypothesis. Confirm the exact displayed operation list, artifact, fingerprint, and producer authority. If needed, authorize preparation limited to the selected file. Review the retained native report and the resulting verification obligations.
5. Publish a revision. Read its evidence and verification obligations, optionally reverify the retained evidence, and approve the selected digest. Revision approval authorizes the plan artifact. Candidate analysis and provider disclosure each have their own authorization.

The plan records observed, inferred, and unknown statements. A resolved citation establishes reference membership. Independent native verification checks authority and integrity. Only a typed observation or explicit statement of developer intent can supply a known fact in the plan. A task plans an obligation by supplying an explicit verification input, expected observation, property, and scope. Candidate confirmation binds the normalized proposed changes to the exact native operations. Editing either invalidates affected associations. Retirement checks include cohorts introduced by predecessor tasks. Missing evidence and consequential unknowns qualify the revision. The checks establish consistency within the encoded fragment.

## Interfaces and retention

Use `buildlens plan --help` and `buildlens tools --help`. Plan routes are under `/api/v1/projects/{project}/plans`. Tool discovery, invocation, and receipts are under `/api/v1/projects/{project}/snapshots/{snapshot}/tools`. Use the discovery schema for tool arguments. The Plan Workspace, revision export endpoint, and `buildlens plan export` use the same canonical revision bytes. Hash the exported bytes with SHA-256 to compare against the published revision digest. Standalone CLI tool failures return a nonzero exit status and the structured receipt.

Migration `0022_engineering_plans` adds scoped plan checkpoints, immutable revision payloads, approvals, and tool receipts. It adds indexes for locating Architecture and Flow anchors. Current revisions bind receipt digests and recheck the exact scoped native projections. Older revisions and receipts remain readable with their original provenance qualifications. Reopening a snapshot source excerpt requires matching admitted bytes. Live Git observations are advisory and their hunks are transient. The adapter captures the metadata through no-follow directory descriptors and runs Git against a private bounded copy. Layouts that exceed the metadata limit or require indirection return an explicit failure.

Scoped Architecture and Flow queries retain selected verified relationships without hydrating complete graphs. Positive witnesses carry their original verdicts. Incomplete neighborhoods do not prove repository-wide absence. Full flow tracing retains its existing native contract and runs under admission limits. Candidate analysis preserves the Stage 16 supported operation matrix and the open C5 acceptance decision.

`run_test` is registered with a reserved typed contract and returns `ISOLATED_EXECUTION_UNAVAILABLE`. This is the owner-approved deferral of target-code execution. Plans can record future checks and static evidence about tests. A plan approval is never a test execution result.

## Investigator handoff and shared policy

Stages 19–20 add the [Investigator workspace](INVESTIGATIONS.md). Its delivered scope was founder accepted on 2026-12-06. Explicit handoff links a terminal investigation report digest and selected conditional findings into a Plan. Plan independently reacquires native evidence and retains its own obligations, model-request approvals and publication lifecycle. Historical, semantic or unreverified material remains qualified; imported disclosure provenance follows the Plan, and missing provenance or local-only material blocks external disclosure.

The shared dispatcher now uses a typed confirmed Impact capability, checks both snapshot authorities for retained Impact comparisons, and exposes scoped graph continuations under shared work budgets. Receipt and Plan revision serialization remain compatible. These changes and their local verification are recorded in the [Stages 19–20 report](STAGES19_20_IMPLEMENTATION_REPORT.md). Independent review and live-provider quality gates remain separate from founder acceptance of that delivered scope.

## Bounded provider comparison

Use the eight predeclared case families below. Freeze concrete source digests, snapshot IDs, objectives, independently defined expectations, and starting retrieval packet digests before collecting outputs. Use the same provider, model, starting retrieval, and cumulative request/token ceilings for both arms. Produce the baseline with conventional retrieval and structured model prompting. Produce the BuildLens arm through the actual planning APIs. Give the reviewer a common-format projection of each plan with identity and implementation details stripped, and keep the blind assignment sealed until labels are returned.

| Case ID | Required discriminator |
| --- | --- |
| `candidate-api` | An exact, supported API operation identifies a specific compatibility consequence and applicable verification. |
| `rollout-interaction` | Consumer and producer changes interact. A retirement or rollout gate prevents an unsafe intermediate state. |
| `migration-invariant` | The required data invariant covers data preparation, mixed schema states, and recovery. |
| `layer-violation` | A concrete owner-rule violation or a declared limitation follows from a witnessed dependency. |
| `unknown-consumer` | Missing evidence about a material external consumer changes the recommendation or remains unresolved. |
| `unsupported-assertion` | A valid citation attached to an unsupported assertion stays qualified. |
| `omitted-obligation` | A critical independently derived obligation survives omission by the synthesis response. |
| `scoped-large-repository` | A scoped architecture and producer/consumer witness informs a strategy and verification without graph hydration. |

From `backend` run `PYTHONPATH=src uv run python scripts/planning_evaluation.py --help`. Use `fixture` to obtain each deterministic synthetic source manifest and its expected observations. After indexing the fixtures and capturing starting retrieval, use `register` to bind the source digests, snapshots, starting retrieval digests, model, and cumulative limits. `freeze` prints the registration digest. `blind` checks the submitted attempt receipts and builds both reviewer views through the same projection. `score` reads independently attested judgments and keeps failed or unjudged cases in the original denominator. The live-provider run and independent labels remain pending for all eight cases. The protocol supports per-case judgments.

## Verification scope

The deterministic and stub paths exercise authority, disclosure, and publication independently from real-model quality. Use `tests/unit/test_planning.py` and `tests/integration/test_engineering_plans.py` for focused checks. The representative generated corpus exercises scoped evidence, high fan-out, and graph-load denial. Its measurements describe that fixture and environment. Previous Stage 15 and Stage 16 verification and performance results, including unresolved acceptance and quality qualifications, keep their recorded source identities.

### Engineering closure on 2 December 2026

- The affected closure selection passed on Python 3.11 and 3.14 with 129 tests on each. It included the populated `0021` upgrade and retained Impact verification. Later changes to scoped rule checks and planning logic received focused verification on both versions.
- The scoped fixture used 910 files and 10,658 Flow edges. It returned a rule violation and a producer/consumer witness with full-graph loading disabled, reported a truncated high-fan-out frontier, and distinguished cancelled and exhausted requests. These are fixture observations.
- Frontend lint, production build, and all 59 frontend tests passed. Isolated Chromium exercised an unanchored objective through evidence acquisition, publication, verification, approval, and reopening. The CLI returned the same retained revision digest.
- Provider behavior was exercised through a controlled stub. The paired live model comparison and independent review have no observed quality result.

### Independent-review corrections on 3 December 2026

- The affected backend selection passed with 132 tests on Python 3.14 and 133 on Python 3.11 after an added recovery case. The final focused selection passed 13 tests on each runtime. It covered candidate binding, receipt tampering, interrupted lease recovery, the configured Gemini preview, Git metadata isolation, canonical export, and the populated migration.
- The 910-file fixture now prepares and publishes a plan with graph hydration disabled. The plan carries a scoped Architecture violation and an API consumer witness with linked obligations. The fixture still represents one local workload.
- Frontend lint, production build, and all 60 tests passed. Chromium exercised plan creation, evidence preparation and inspection, publication, verification, approval, and reopening. The API and CLI returned canonical revision exports with the same SHA-256 digest.
- All eight synthetic comparison cases passed a mechanical packet check. The check rejected mismatched snapshot, model, and usage and retained missing labels in the denominator. Live provider outcomes and independent judgments remain open.
