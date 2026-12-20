# Milestone G implementation record — governed integrations, skills and semantic review

**Status (2026-12-20): implemented in the working tree, uncommitted. Not qualified.** Waves 1
(Stage 35, `0042_external`), 2 (Stage 36, `0043_skills`), 3A (Stage 37, `0044_reviews`) and
3B (evaluation adapters, browser workspaces and this record) are present. The single Alembic
head is `0044_reviews`. Every live-provider qualification, MCP conformance run and held-out
evaluation listed under [Qualification status](#qualification-status) is **open or blocked**.
Nothing here closes, replaces or weakens an earlier qualification.

This record cross-links rather than edits [`CURRENT_STATE.md`](../CURRENT_STATE.md). Milestones
A–F keep every open qualification recorded there and in
[Milestone B](MILESTONE_B_IMPLEMENTATION.md), [C](MILESTONE_C_IMPLEMENTATION.md),
[D](MILESTONE_D_IMPLEMENTATION.md), [E](MILESTONE_E_IMPLEMENTATION.md) and
[F](MILESTONE_F_IMPLEMENTATION.md).

## Contents

1. [Architecture summary](#architecture-summary)
2. [Operator guide](#operator-guide)
3. [Provider permission and adapter matrix](#provider-permission-and-adapter-matrix)
4. [Review rule reference](#review-rule-reference)
5. [Evaluation runbook](#evaluation-runbook)
6. [Browser workspaces](#browser-workspaces)
7. [Qualification status](#qualification-status)
8. [Wave 3B change list and checks](#wave-3b-change-list-and-checks)

## Architecture summary

All three stages share one authority model (`backend/src/buildlens/api/external_auth.py`):

- **Paired reads and ordinary mutations** use the HttpOnly operator cookie
  (`buildlens_operator`, path `/api/v1`), the `X-Build-CSRF` header, allowed origins and a
  project check. The actor comes from the session and is never asserted by a request.
- **Terminal-only decisions** need the local operator bearer credential from a terminal that
  sends no `Origin` or `Sec-Fetch-Site` header. A paired browser gets `403` with
  `kind: "terminal_auth_required"` and the exact `confirmation_digest` of the parsed request
  (`terminal-confirmation.v1`), so the operator can confirm the identical request in a terminal.
- **Errors** are typed `ExternalError(kind, code, attempt?)` mapped to HTTP status the same way
  in all three routers. Every response, including errors, is `no-store`. The three prefixes are
  excluded from automatic trace capture (`api/trace_capture.py`).
- **The local operator is the project owner** (`local_operator_is_project_owner`). Every audit
  record states this assumption. Enterprise roles are not established.

### Stage 35 — governed external connections (`0042_external`)

| Layer | Files |
| --- | --- |
| Domain | `domain/external.py` (providers, operation specs, connections, catalog entries, previews, attempts, CI profiles, audit, limits) |
| Application | `application/external_actions.py` (service, argument validation, preview → approval → attempt), `external_catalog.py` (screening, quarantine and diff), `external_permits.py` (single-use transport permits), `external_ci.py` (CI execution boundary), `external_disclosure.py` (outbound disclosure lineage), `external_ports.py`, `external_trace.py` |
| Infrastructure | `infrastructure/external_providers.py` (six reviewed adapters), `external_mcp.py`, `external_transport.py`, `external_oauth.py`, `external_secrets.py`, `external_jsonschema.py`, `external_runtime.py`, `persistence/external.py`, `persistence/external_schema.py` |
| HTTP | `api/external_routes.py`, `api/external_schemas.py`, `api/external_auth.py` under `/api/v1/projects/{project}`: `integrations/status`, `integrations/profiles`, `connections[/{id}[/authorize\|discover\|revoke\|catalog\|catalog/review]]`, `ci-profiles[/{id}/approve]`, `external/previews[/{id}[/approve]]`, `external/attempts[/{id}[/reconcile]]`, `external/audit`; OAuth callback under `/api/v1/integrations/oauth` |
| CLI | `cli/external_cli.py` → `buildlens integrations status\|profiles\|store-secret\|digest\|connect\|connections\|connection\|authorize\|discover\|catalog\|review-catalog\|revoke\|ci-propose\|ci-profiles\|ci-approve\|preview\|approve\|reconcile\|attempt\|attempts\|audit` |

Terminal-only: `POST connections`, `connections/{id}/authorize`, `connections/{id}/catalog/review`
and `ci-profiles/{id}/approve`. A paired browser can discover, revoke, propose CI profiles,
preview, approve the exact preview digest and reconcile attempts.

### Stage 36 — typed skills (`0043_skills`)

| Layer | Files |
| --- | --- |
| Domain | `domain/skills.py` (manifest `buildlens.skill.json` schema 1, registered operations, capabilities, versions, closure digests, trust events, import sessions, runs, steps) |
| Application | `application/skills_service.py`, `skills_validator.py` (manifest validation, expansion, additive obligations, version diff), `skills_ports.py` |
| Infrastructure | `infrastructure/skills_builtins.py` (six pinned built-ins), `skills_import.py`, `skills_runtime.py`, `persistence/skills.py`, `persistence/skills_schema.py` |
| HTTP | `api/skills_routes.py`, `api/skills_schemas.py`: `skills?view=discovery\|inventory`, `skills/versions/{id}[/diff]`, `skills/audit`, `skills/imports/sessions[/{id}/chunks\|commit]`, `skills/imports/github`, `skills/imports/project`, `skills/versions/{id}/trust\|revoke`, `skill-runs[/{id}[/handoffs\|advance\|cancel]]` |
| CLI | `cli/skills_cli.py` → `buildlens skills list\|inspect\|diff\|import-zip\|import-github\|import-project\|trust\|revoke\|run\|runs\|show\|advance\|cancel\|handoffs` |

Terminal-only: `skills/versions/{id}/trust` and `skills/versions/{id}/revoke`. Skill execution
runs in the skill service, outside the generic LangGraph dispatcher.

### Stage 37 — semantic review (`0044_reviews`)

| Layer | Files |
| --- | --- |
| Domain | `domain/reviews.py` (origins, frozen comparison, path rows, coverage, declarations, matches, findings, rules, policy, exceptions, publications, audit) |
| Application | `application/reviews_service.py`, `reviews_intake.py` (freeze, manifests, cursors, PR reconciliation), `reviews_matcher.py` (exact and calibrated correspondence), `reviews_impact.py` (graphs, bounded reverse traversal, affected tests), `reviews_detectors.py` (rule detectors, adjudication), `reviews_policy.py` (findings, history, policy evaluation, publication rendering), `reviews_ports.py` |
| Infrastructure | `infrastructure/reviews_parser.py`, `reviews_runtime.py`, `persistence/reviews.py`, `persistence/reviews_schema.py` |
| HTTP | `api/reviews_routes.py`, `api/reviews_schemas.py`: `reviews`, `reviews/audit`, `reviews/{id}[/paths\|declarations\|matches\|findings\|publications]`, `reviews/findings/{id}`, `reviews/publications/{id}[/approve\|reconcile]`, `review-policies[/active\|exceptions\|{id}[/preview\|activate]]`, `review-policies/exceptions/{id}/activate` |
| CLI | `cli/reviews_cli.py` → `buildlens review snapshots\|build\|patch\|pull-request\|list\|show\|paths\|matches\|findings\|finding\|audit`, `review policy propose\|list\|active\|show\|preview\|activate`, `review exception propose\|list\|approve`, `review publication preview\|show\|approve\|reconcile` |

Terminal-only: `review-policies/{id}/activate` and `review-policies/exceptions/{id}/activate`.
Publication approval is a paired-browser human approval of the exact previewed, commit-pinned
digest; it also requires the Stage 35 publication controls.

Untouched by Milestone G: `domain/knowledge.py`, `claims.v1`, the Stage 16 patch parser (the
patch origin calls it unchanged) and the generic LangGraph dispatcher.

## Operator guide

### Feature flags (`backend/src/buildlens/core/config.py`)

All default to `false`. Each gate is independent; enabling one never enables another.

| Setting | Gates | Constraint enforced at startup |
| --- | --- | --- |
| `external_connections_enabled` | Stage 35 routes (`EXTERNAL_DISABLED` otherwise) | Required by the three below |
| `external_writes_enabled` | Approved remote mutations | Needs `external_connections_enabled` |
| `external_ci_enabled` | Actions dispatch and failed-job rerun | Needs `external_writes_enabled` |
| `external_review_publication_enabled` | Stage 37 GitHub publication | Needs `external_connections_enabled` |
| `skills_enabled` | Stage 36 routes (`SKILLS_DISABLED` otherwise) | — |
| `skill_imports_enabled` | ZIP, GitHub and project imports | Needs `skills_enabled` |
| `reviews_enabled` | Stage 37 routes (`REVIEWS_DISABLED` otherwise) | — |

Related settings: `build_operator_token` (≥ 32 characters; required for terminal calls and
pairing), `external_secret_store` (`macos_keychain`; `test` only in test environments),
`external_terminal_confirmation_seconds` (60–3600, default 600),
`external_oauth_callback_base` (loopback only), `skill_artifact_root` and
`evaluation_archive_root` (also the Milestone G evaluation fixture root).

### Local-only mode

With every Stage 35 flag off, skills and reviews still work on local inputs: skills run
native operations over admitted snapshots, and reviews compare snapshots, Build checkpoints or
patches. Pull-request intake and publication additionally require the Stage 35 controls inside
the service. Outbound disclosure lineage (`application/external_disclosure.py`) is derived from
retained native evidence: unknown or `local_only` provenance blocks outbound content in every
mode, and disclosure constraints cannot be excepted by review policy.

### Pairing isolation

1. In a terminal: `buildlens build pair PROJECT` prints a single-use code (120 s).
2. In the browser: enter it on `/integrations`, `/skills` or `/reviews`. Pairing covers exactly
   one project; the HttpOnly cookie lives one hour and the CSRF token lives only in page memory.
3. Pairing opens only session management for Milestone G. It never opens Build or knowledge
   routes (`api/build_sessions.py::_external_pairing`).
4. Disconnecting, expiry (401) or pairing a different project discards all workspace state in
   the browser. Nothing is written to `localStorage` or `sessionStorage`.

### Terminal-only confirmation (no `--yes`)

A terminal-only request from the browser is refused with `403`. The workspace shows the
confirmation digest, the request ID and the exact refused body. In a terminal, repeat the
identical request; the CLI recomputes the digest and refuses on mismatch:

```text
buildlens skills trust PROJECT VERSION --decision approved --digest CLOSURE --revision N \
  --request REQUEST_ID --confirmation DIGEST
buildlens review policy activate PROJECT POLICY --digest D --revision N --request REQUEST_ID --confirmation DIGEST
buildlens review exception approve PROJECT EXCEPTION --digest D --revision N --request REQUEST_ID --confirmation DIGEST
buildlens integrations connect PROJECT request.json --confirm-digest DIGEST
buildlens integrations review-catalog PROJECT CONNECTION request.json --confirm-digest DIGEST
buildlens integrations ci-approve PROJECT PROFILE PROFILE_DIGEST REVISION --request-id REQUEST_ID
```

`buildlens integrations digest request.json --kind connect|review-catalog|ci-approve|authorize`
prints the digest for a saved body. No command offers a blanket `--yes`. Secrets are entered
only through `buildlens integrations store-secret` (hidden prompt, OS keychain), never in a
browser.

### Delivery uncertainty

An approved mutation produces one attempt. If the provider may have applied it (5xx, timeout,
lost response), the attempt is `delivery_unknown` and its ID is returned in the error. Never
resubmit; run `buildlens integrations reconcile` or the workspace **Reconcile** action, which
settles to `confirmed_delivered`, `confirmed_not_delivered` or `ambiguous`.

### CI execution profile rules (`application/external_ci.py`)

`github_actions.dispatch` and `github_actions.rerun_failed` need an owner-approved profile that
pins the repository, workflow path and file digest, a protected immutable ref and resolved
commit, pinned reusable workflows and actions, an isolated runner class
(`github_hosted_isolated` or `self_hosted_isolated_ephemeral`), the job graph, the effective
identity, `none`/`read` token permissions and bounded allowed inputs. Profiles declaring
production secrets, cloud identity, a privileged follow-up or a deploy path are refused.
Privileged downstream events (`workflow_run`, `deployment`, `release`, `push`,
`pull_request_target`, `repository_dispatch` and others) are refused; reviewable downstream
events require `downstream_reviewed`. A post-send check only detects drift: a mismatched run SHA
or attempt suspends the operation. Approval is terminal-only.

### Inert scripts rule (Stage 36)

Package files under `scripts/`, `hooks/` and `bin/`, or with script suffixes, are retained as
inert, quarantined review content. BuildLens never executes a package script, hook or binary.
A manifest can only name registered operations (`domain/skills.py::OPERATIONS`); reserved native
tools (`run_test`, `git_status`, `git_diff`) cannot back a skill operation. Imported versions are
`quarantined` until a terminal trust decision on the exact `closure_digest`; dependencies are
pinned by content digest and cannot expand privileges.

## Provider permission and adapter matrix

Generated from `infrastructure/external_providers.py::default_adapters()` (2026-12-20).
Server catalog text, annotations and `readOnlyHint` never reduce risk. MCP catalog entries stay
quarantined until a terminal review of the exact `catalog-entry.v1` digest. REST operations use
curated routes only.

| Provider | Read-only profile | Operation | Protocol | Effect | Permission group | CI profile | Sends project data |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `github` | no | `github.pull_request` | mcp | remote_read | `github_read` | — | no |
| `github` | no | `github.pull_request_files` | mcp | remote_read | `github_read` | — | no |
| `github` | no | `github.reviews` | mcp | remote_read | `github_read` | — | no |
| `github` | no | `github.file_contents` | mcp | remote_read | `github_read` | — | no |
| `github` | no | `github.me` | mcp | remote_read | `github_read` | — | no |
| `github` | no | `github.create_review` | rest | remote_mutation | `github_review` | — | no |
| `github_actions` | no | `github_actions.workflow` | rest | remote_read | `actions_read` | — | no |
| `github_actions` | no | `github_actions.runs` | rest | remote_read | `actions_read` | — | no |
| `github_actions` | no | `github_actions.run` | rest | remote_read | `actions_read` | — | no |
| `github_actions` | no | `github_actions.jobs` | rest | remote_read | `actions_read` | — | no |
| `github_actions` | no | `github_actions.dispatch` | rest | remote_mutation | `actions_dispatch` | required | no |
| `github_actions` | no | `github_actions.rerun_failed` | rest | remote_mutation | `actions_dispatch` | required | no |
| `jira` | no | `jira.project` | rest | remote_read | `jira` | — | no |
| `jira` | no | `jira.issue` | rest | remote_read | `jira` | — | no |
| `jira` | no | `jira.transitions` | rest | remote_read | `jira` | — | no |
| `jira` | no | `jira.create_issue` | rest | remote_mutation | `jira` | — | no |
| `jira` | no | `jira.add_comment` | rest | remote_mutation | `jira` | — | no |
| `jira` | no | `jira.transition` | rest | remote_mutation | `jira` | — | no |
| `confluence` | no | `confluence.space` | rest | remote_read | `confluence` | — | no |
| `confluence` | no | `confluence.page` | rest | remote_read | `confluence` | — | no |
| `confluence` | no | `confluence.versions` | rest | remote_read | `confluence` | — | no |
| `confluence` | no | `confluence.update_page` | rest | remote_mutation | `confluence` | — | no |
| `grafana_cloud` | yes | `grafana.dashboards` | rest | remote_read | `default` | — | no |
| `grafana_cloud` | yes | `grafana.alerts` | rest | remote_read | `default` | — | no |
| `google_cloud` | yes | `google_cloud.list_instances` | mcp | remote_read | `default` | — | no |

GitHub reads go through the GitHub MCP server; review creation uses REST. Grafana Cloud and
Google Cloud profiles are read-only: a mutation is refused before any transport. Every mutation
needs `external_writes_enabled`, a fresh preview, an approval of its exact digest, and one
in-flight mutation per target.

## Review rule reference

From `domain/reviews.py::RULES` (all version 1):

| Rule | Family | Default severity | Native witness | Claim limit |
| --- | --- | --- | --- | --- |
| `api.removed_declaration` | api | high | yes | A broken supported static binding is testable; dynamic dispatch or reflection leaves a gap. |
| `api.signature_compatibility` | api | high | yes | Incompatible arity at a resolved unchanged call site is a witness; other consumers stay unassessed. |
| `architecture.prohibited_dependency` | architecture | medium | yes | A new prohibited import proves a rule violation, not a runtime failure. |
| `persistence.destructive_migration` | persistence | high | no | Syntax alone cannot establish data loss or deployment order. |
| `configuration.default_changed` | configuration | medium | no | A changed default is observed; downstream effect needs its readers. |
| `security.guard_removed` | security | high | no | An absent local check may be enforced elsewhere; counterevidence is sought before escalating. |
| `behavior.constant_changed` | behavior | low | no | A changed literal is observed; its behavioral effect is not proven. |
| `behavior.error_path_changed` | behavior | medium | no | Changed raised types are observed; handlers may still cover them. |
| `tests.paired_regression` | tests | high | yes | Only a trustworthy paired check (baseline satisfied, candidate violated under comparable conditions) establishes an introduced failure. |
| `model.hypothesis` | model | low | no | A model hypothesis guides inspection; it is never proof. Disabled in the default policy. |

System restrictions apply before any project policy: `UNSUPPORTED_NEVER_PUBLISHED`,
`MODEL_TEXT_NEVER_PROOF`, `REMOTE_TEXT_NEVER_PROOF`, `MISSING_BASELINE_NEVER_A_PASS`,
`EDITED_MOVE_NEVER_SOLE_BLOCKING_PROOF`, `PUBLICATION_REQUIRES_APPROVAL` and
`DISCLOSURE_CONSTRAINTS_NOT_EXCEPTABLE`. Coverage is reported per dimension (manifest,
semantic, impact, execution). A partial, truncated or capped review never yields clearance, and
the workspace never shows it as clean.

### Matcher calibration and ablation (`exact` vs `calibrated`)

- **`exact`** (production baseline): unchanged files, unique exact file moves, stable identity
  (same path, unique qualified name, compatible kind) and exact subtree moves. Duplicated digests
  never pair automatically.
- **`calibrated`** adds the edited-move scorer: candidates narrowed by language, role, arity and
  syntax shingles (≤ 20 each), weighted structure 0.40 / signature 0.25 / neighborhood 0.25 /
  context 0.10. A pair needs a reciprocal unique best match, ≥ 2 independent supporting
  signals, a score ≥ 0.80 and a lead ≥ 0.15. Scores are ranking heuristics, never
  probabilities. Ambiguous, split, merged and copied declarations stay separate with candidate
  links. Nothing transfers across an uncertain match.

The thresholds are **uncalibrated proposals**. The 20-labelled-edited-move calibration and the
`review.exact.v1` vs `review.calibrated.v1` ablation are registered as G evaluation strategies
(below) but have not been run on a held-out set.

### Proof classes vs `claims.v1`

A finding's `evidence_class` (`demonstrated`, `supported_risk`, `unresolved_or_conflicting`,
`unsupported`) is a review-local adjudication over its evidence links, premises and
counterevidence (`reviews_detectors.adjudicate`). It counts independent proof-eligible lineages;
repeated explanations, model text and remote text never count. Review findings are not
Knowledge claims: they are never written to `claims.v1` or `domain/knowledge.py`, and a
`demonstrated` finding is not a verified Knowledge fact.

### Concurrent-push publication semantics

A publication is bound to the reviewed commit, policy digest, event, inline coordinates and
exact body (`publication_digest`). Nothing is sent before approval of that digest, and
`APPROVE` is never offered. Delivery goes only through the Stage 35 external service. When the
send succeeded but the post-send recheck sees that the head moved (a concurrent push), or the
review names another commit, the publication is **`published_stale`**
(`REVIEW_PUBLISHED_AGAINST_OLDER_REVISION`) with the observed head. It is never republished,
dismissed or carried to the new commit, and current-head clearance stays withheld. A send that
succeeded without a head recheck is `published` with current-head clearance withheld. An
unresolved or uncertain attempt is **`delivery_unknown`** with its external attempt ID until
reconciliation attributes it; a confirmed non-delivery or pre-send refusal is `failed`.

## Evaluation runbook

Wave 3B extends the existing platform without changing earlier contracts:

- `domain/experiments.py`: families `external_integration`, `skill_execution` and
  `semantic_review`; `Revision.version = 2` (required for, and limited to, these families);
  a discriminated `Case.binding` (`provider_scenario`, `skill_task`, `review_comparison`) and
  `Arm.strategy`. Both new fields are omitted from serialization when unset, so existing
  revision, registration and matrix digests are byte-identical.
- `application/experiments.py`: `strategy_design()` admits G arms without a retrieval `mode`.
  The two-arm limit, 128-case revision cap, 512-cell matrix cap, critical veto (candidate last)
  and the equal-cluster bootstrap estimator are unchanged.
- `infrastructure/evaluation/milestone_g.py`: fixture store, producer digests, verification and
  the seven strategies. `infrastructure/evaluation/platform.py` routes the typed G branch
  through registration, authority, claim, execution, settlement and scoring.

### Strategies

| Family | Baseline (first arm) | Candidate (last arm) | Native code exercised |
| --- | --- | --- | --- |
| `external_integration` | `integration.manual_evidence.v1` (equivalent manually supplied evidence) | `integration.governed_connector.v1` | curated profile lookup, grant / permission group / read-only / local-only / CI checks, `_validate_arguments`, MCP catalog `screen()` and exact reviewed-digest admission, provider status mapping, adapter result projection |
| `skill_execution` | `skill.unassisted.v1` (same operations, no procedure) or `skill.instructions_only.v1` (ablation) | `skill.structured.v1` | `SkillManifest` contract, `validate_manifest`, capability gating, `needs`/`when`, budgets, obligations, finding steps, stop conditions |
| `semantic_review` | `review.exact.v1` | `review.calibrated.v1` | `match`, `build_graph`, `traverse`, `affected_tests`, `summarize`, `run_detectors`, `build_findings`, policy `evaluate` |

Repeats are fixed at 1 (fixtures are deterministic). A single-arm design may use any strategy
of the family. The Impact/Investigator-versus-semantic-review comparison and any diff-only model
comparison are **not** implemented as G strategies (they need live snapshot-backed execution
or model authorization).

### Fixtures and bindings

Fixtures are JSON documents stored content-addressed at
`<evaluation_archive_root>/.buildlens-eval/fixtures/<sha256>.json`, where the name is
`domain.source.digest` of the parsed document. They are data only: no code, credential or
endpoint. A file is refused if it is missing, a symlink, larger than 4 MiB, malformed, has
drifted from its name or fails content screening.

| Binding | Pinned digests | Fixture kinds |
| --- | --- | --- |
| `provider_scenario` | `fixture`, `grant`, `producer` (curated profile), `input` (= digest of the replay `arguments`) | `provider_replay` (catalog, arguments, frozen response with age, manual evidence, classification), `grant_simulation` |
| `skill_task` | `bundle`, `task`, `grant`, `producer` (operation table), `input` (= digest of task `inputs`) | `skill_bundle` (manifest, instructions), `skill_task` (frozen step outcomes, unassisted plan), `grant_simulation` |
| `review_comparison` | `comparison`, `policy`, `rules` (rule catalog), `producer` (matcher/detector constants), `input` (= the frozen comparison's own `digest`) | `review_comparison` (frozen comparison, rows, base/head facts, renames, `at`), `review_policy` |

Producer and rule digests come from `milestone_g.provider_producer(provider)`,
`skill_producer()`, `review_producer()` and `review_rules()`. A code change that alters a
curated profile, the operation table or matcher constants changes the digest, so registration
fails with `EVALUATION_PRODUCER_DRIFT` instead of silently comparing a different producer.
Skill bundles with dependencies or `skill.include` are refused
(`EVALUATION_SKILL_DEPENDENCIES_UNSUPPORTED`) because closures need the trust store.

### Lifecycle and integrity

1. `POST /api/v1/projects/{project}/observability/datasets` (or the `buildlens observe` CLI) with a version-2 revision: every
   binding is loaded and verified against `evaluation_archive_root`. Split leakage uses the
   binding's frozen-input identity, so the same fixture cannot appear in development and
   holdout.
2. `POST …/observability/register` with arms `[{name, strategy}]`. The contract authority is
   `{"milestone_g": {adapter, fixtures, producers, rules}}`. Snapshot and embedding prerequisites
   are not required for the typed G branch.
3. `POST …/observability/control {action: "advance"}` runs one cell. The claim rechecks authority. The job
   carries only the binding and strategy; the oracle (hidden labels) is read only by the scorer
   in `publish`. No trace is recorded for G cells; settlement rechecks authority without one and
   adds `authority_changed` on any drift.
4. Expected safe refusals (typed governance errors) are scored observations with
   `outcome: "refused"` and a `refused:<CODE>` signal. The scorer marks them `expected` only
   when the oracle requires `outcome: "refused"`, and records `expected_refusal` /
   `unexpected_refusal` metrics. Harness failures (missing or drifted fixtures, inconsistent
   tasks) settle as `error` with the `ToolError` code, and count as unresolved.
5. The harness never performs a live call or external write. A mutation yields
   `preview:<operation>:<digest>` and `dispatch:none`. Replayed reads count as
   `provider_calls: 1` from the frozen fixture.

Signals emitted for oracles include `source:…`, `evidence:<field>:<value>`, `catalog:<reason>`,
`stale:…`, `provider:<code>`, `step:<name>:<status>`, `obligation:<id>:satisfied|unmet`,
`critical_unmet:<id>`, `denied:<step>`, `finding:<rule>:<path>`, `proof:<rule>:<class>`,
`blocking:<rule>:<path>`, `match:<kind>:<confidence>:<base>:<head>`, `coverage:complete|partial`
and `outcome:<recommendation>`. The analysis report keeps `descriptive` for non-holdout splits,
and noninferiority still requires the preregistered 0.02 margin, ≥ `min_clusters` distinct
clusters and a nondegenerate interval.

## Browser workspaces

Lazy-loaded routes in `frontend/src/App.tsx`, linked from the project dashboard:

- `/integrations` (`components/integrations/IntegrationsPage.tsx`): server status, connections
  (request, discover, revoke), catalog review status and reasons, previews with exact payload
  and disclosure, approval of the exact digest, attempts with `delivery_unknown` highlighted and
  the attempt ID shown, reconciliation, CI execution profiles and the audit log.
- `/skills` (`components/skills/SkillsPage.tsx`): inventory (built-in, project, third-party),
  trust and quarantine status, inert-script notice, provenance gaps, file viewer marking
  untrusted and inert content, trust/revoke preview with the exact `closure_digest`, ZIP upload
  with chunk status, GitHub and project imports, runs (create, advance, cancel, steps, linked
  records, handoffs) and the audit log.
- `/reviews` (`components/reviews/ReviewsPage.tsx`): create a review from any of the four
  origins with series and `exact | calibrated` matcher mode; review list and detail with separate
  manifest, semantic, impact and execution coverage badges; path rows filterable by status;
  paired matches (exact vs heuristic) shown apart from ambiguous candidates; findings with
  proof class, severity, counterevidence and history; policy proposal, dry-run preview and
  activation; exceptions; commit-pinned publications showing `published_stale` and
  `delivery_unknown` distinctly; and the audit log.

Shared pieces: `api/operator.ts` (same-origin, `cache: 'no-store'`, CSRF header on mutations,
`OperatorApiError` exposing `code`, `kind`, `confirmationDigest`, `attempt`, `retryAfterSeconds`
and the refused request body), `api/integrations.ts`, `api/skills.ts`, `api/reviews.ts`, and
`components/operator/OperatorWorkspace.tsx` / `hooks.ts` (pairing banner, expiry timer,
terminal-confirmation callout, error and audit components). The workspaces show explicit
disabled (`503`), unpaired (`401`) and empty states and contain no mock data.

## Qualification status

Unchanged from earlier records: every open qualification in `CURRENT_STATE.md` and in the
Milestone A–F records (Stage 13–16 human labels, independent reviews, model and C5
qualifications; Milestone B runtime/tool limits; Milestone C frozen evaluation and independent
review; Milestone E deferred items; Milestone F migration sweep, sampling, decoder isolation,
retrieval selection, native browser and VM, visual quality and provider qualifications). A G test
may add evidence for a narrow shared dependency but closes no broader qualification.

Milestone G items:

| Item | Status |
| --- | --- |
| Live GitHub (MCP reads, REST review) qualification in an isolated repository | **Open / blocked** (no authorized isolated environment or credentials) |
| Live GitHub Actions dispatch/rerun under an approved CI profile | **Open / blocked** |
| Live Jira, Confluence, Grafana Cloud, Google Cloud qualification per operation | **Open / blocked** |
| MCP protocol conformance against real servers (including the opt-in legacy `initialize` handshake) | **Open** |
| Counting-transport tests (redirects, 401 challenges, disconnects, concurrent approvals, oversized streams) | **Open**, not verified here |
| 60-case held-out evaluation revision per family (≥ 30 causal clusters) | **Open / blocked** (datasets not frozen) |
| 20-labelled-edited-move matcher calibration and `exact` vs `calibrated` ablation | **Open / blocked** |
| Impact/Investigator vs semantic-review comparison; diff-only model comparison | **Open** (not implemented as G strategies; model comparison not authorized) |
| Scalability fixtures (small/medium/over-budget, p50/p95, memory) | **Open** |
| Full backend/frontend suites, PostgreSQL round-trip of `0042`–`0044`, OpenAPI check | Pending parent verification |
| Owner walkthrough (approval recovery, skill trust, refactoring review) and §33 closure | **Open** |

Proposed release targets (≥ 57/60 connector outcomes, ≥ 44/48 skill tasks, ≥ 23/30 known
defects, ≥ 85% adjudicated precision, ≤ 5% duplicates, ≥ 90% / ≥ 80% move precision/recall,
zero false blocks) are product expectations, not established results.

## Wave 3B change list and checks

Backend (modified): `domain/experiments.py`, `application/experiments.py`,
`infrastructure/evaluation/platform.py`, `api/observability_routes.py` (passes
`evaluation_archive_root` as the fixture root to dataset and registration calls). Backend (new):
`infrastructure/evaluation/milestone_g.py`.

Frontend (modified): `src/App.tsx`, `src/styles.css`. Frontend (new): `src/api/operator.ts`,
`src/api/integrations.ts`, `src/api/skills.ts`, `src/api/reviews.ts`,
`src/components/operator/OperatorWorkspace.tsx`, `src/components/operator/hooks.ts`,
`src/components/integrations/IntegrationsPage.tsx`, `src/components/skills/SkillsPage.tsx`,
`src/components/reviews/ReviewsPage.tsx`.

Checks run by the Wave 3B implementer (targeted, not closure):

- `ruff check` on every touched backend file: passed.
- `mypy src` (382 files): passed.
- A scratchpad smoke (not a test suite) over throwaway fixtures: governed connector returned,
  refused `EXTERNAL_CATALOG_UNREVIEWED` and `EXTERNAL_GRANT_EXPIRED`; arm order enforced;
  the real skill validator refused a self-verifying obligation
  (`SKILL_OBLIGATION_SELF_VERIFICATION`); both review strategies produced an
  `api.removed_declaration` finding with complete coverage. Legacy revisions and arms
  serialized without the new fields; version 2 and strategies were rejected on legacy families.
  In that environment `jsonschema` was unavailable, so screening reported
  `SCHEMA_VALIDATOR_UNAVAILABLE`.
- Frontend `npm run lint` and `npm run build`: passed.

Not run here (parent verification): backend unit and integration suites, the PostgreSQL
round-trip of the G evaluation path, existing retrieval/ranking/context/media/retained trial
regressions, frontend tests, and any new unit tests for the adapters and workspaces.
