# BuildLens Stages 17–18 — Final implementation explainer

Engineering Planning Intelligence and Native Tool System · 3 December 2026 · India time

This document teaches the delivered implementation, including the independent-review corrections. It is an explanation and source-navigation artifact, not a new technical review, an acceptance decision, or a verification campaign. Examples explicitly described as illustrative are teaching examples, not observed runs.

## Reading guide and implementation identity

The strongest accurate description of this milestone is: **a snapshot-bound engineering planning workbench, backed by a reusable allowlisted tool dispatcher, native analytical evidence, bounded structured generation, deterministic consistency checks, and retained revisions.** It proposes and checks plans; it does not implement them or execute their tests.

The following identity was checked against the working tree while preparing this document:

```text
Git base / current HEAD: 3d1cb5a5282832db684602bdb63138725d3df91e
Corrected source manifest:
  /private/tmp/buildlens-plan-correction.wWOpSe0z/final-source.json
Manifested files: 473
Aggregate SHA-256:
  fca4730402a7bbc4b69f04491f49f6763640eea96dc200c3670218212f6fbe5a
Individual file mismatches: 0
Plan contract: plan.v1
Consumed projection contract for new revisions: projection.v2
Deterministic obligation contract: engineering-obligations.v1
Native tool contract versions: 1
Inherited Impact contracts: impact.v5 / impact-syntax.v8
Additive migration: 0022_engineering_plans
```

The aggregate is SHA-256 of the manifest's `sha256` mapping serialized with sorted keys and compact JSON separators. Recomputing it produced the recorded aggregate above; every listed file's bytes also matched. This is an identity for the retained source set, not a commit containing the milestone, a signature, or proof of behavior. The checkout contains the milestone as modified and untracked work. The pre-existing `backend/src/buildlens/application/flow_trace 2.py` is unrelated untracked material and was preserved. This document is outside the 473-file source manifest. [Final source manifest][E-final]

Three historical identities must remain separate:

| Point in the milestone | Identity and what is established |
| --- | --- |
| Starting implementation baseline | The approved consolidated plan records base `3d1cb5a…` and seven pre-existing differences from the retained Stage 16 analyzer manifest. The initial implementation/closure logs establish a sequence of runs, but do not contain a matching complete final source manifest. An exact initial-closure tree digest cannot responsibly be supplied. |
| Independently reviewed implementation | Same base plus 38 changed/new stage files, excluding `flow_trace 2.py`; the review records path/content digest `87b54ffec751462b591853b485bda6ca5c8eeb83a5b2068002f57ef0bda3a711`. This is a digest over that changed-file list, not the same population or serialization as the final 473-file manifest. |
| Corrected implementation explained here | The 473-file `fca47304…6fbe5a` manifest above, with zero current mismatches. The final focused receipts and browser/CLI closure belong to this correction sequence. Earlier broad receipts remain earlier checkpoints, not a fictional broad pass over all final bytes. |

The approved plan and implementation report were recovered from the retained chat **“Plan Stages 17–18 Intelligence”** (`01a232b4-2f09-72a1-b54c-8c16c1d13b89`). The independent F1–F12 review and correction completion were recovered from **“Review Stages 17–18 implementation”** (`01a23846-6faa-7cb0-93bd-185b52c9f492`), including the owner's subsequent “fix everything” instruction. These are retained conversation records, not separate repository report files. The R1–R9 approval is retained in the [refinement attachment][E-refinements]. Where a requested standalone closure artifact was not found, this report identifies the available record instead of inventing one.

**Gate qualification:** F1–F11 have corrective implementations addressing their concrete mechanisms, with bounded verification described in §23–24. This does not mean every originally requested negative case has an individual final receipt or that an independent acceptance re-review occurred. F12's packet mechanics were strengthened, but the eight-case live-provider comparison and independent judgments remain open. Stage 16 C5 broader-operation scope and owner acceptance remain unresolved. The approved unavailable `run_test` capability remains a deliberate deferral. Earlier quality and acceptance qualifications remain in force. Producing this document does not close the owner's understanding gate. [Current state][D-state], [planning notes][D-planning]

## Table of contents

1. [Understanding Stages 17–18 from first principles](#s1)
2. [Complete combined architecture](#s2)
3. [File-by-file implementation walkthrough](#s3)
4. [Native tools: concepts, dispatch, identities, and receipts](#s4)
5. [Every registered tool](#s5)
6. [Engineering intent and requirement intelligence](#s6)
7. [Repository-grounded evidence acquisition](#s7)
8. [Deterministic engineering obligation derivation](#s8)
9. [Candidate-specific impact reasoning](#s9)
10. [Architectural alternatives and decision reasoning](#s10)
11. [Task decomposition and dependency algorithms](#s11)
12. [Risk, uncertainty, and engineering decisions](#s12)
13. [Verification planning](#s13)
14. [LLM integration and bounded orchestration](#s14)
15. [Evidence integrity, claim semantics, and reproducibility](#s15)
16. [Structured plans, persistence, and revisions](#s16)
17. [Security, authorization, and execution boundaries](#s17)
18. [Performance, resources, and operational behavior](#s18)
19. [Product workflows and interfaces](#s19)
20. [End-to-end walkthroughs](#s20)
21. [Integration with Stages 1–16](#s21)
22. [Important algorithms and engineering decisions](#s22)
23. [R1–R9 and independent-review correction disposition](#s23)
24. [Verification, quality evaluation, and performance evidence](#s24)
25. [Capability matrix, limitations, and practical usage](#s25)
26. [Glossary and technical questions](#s26)

[Source and retained-evidence index](#sources)

<a id="s1"></a>
## 1. Understanding Stages 17–18 from first principles

### 1.1 From understanding software to deciding how to change it

Suppose an order API currently accepts requests without a `tenant_id`. The developer asks: “Introduce tenant-aware authorization without disrupting existing users or weakening security.” Finding the endpoint is useful, but it does not answer whether the tenant should come from a signed identity, a URL, a database association, or a request body. It does not identify every older client. It does not establish which deployment can happen first.

An **objective** is the desired outcome: tenant-aware access. A **requirement** describes behavior the outcome must have: users may access only their tenant's orders. A **constraint** restricts acceptable solutions: preserve existing clients, or keep domain code independent of persistence. An **implementation task** is a unit of proposed work: add an authenticated tenant context to a particular application boundary. A task is a means; the requirement is the property that makes the task useful.

Understanding a codebase asks what exists, how it is connected, and what the available evidence supports. Planning asks which future changes should be made, under what assumptions, in which order, and with which observations needed to accept them. Several legitimate answers can fit the same existing code. Extending a current authorization boundary may be easier to migrate; introducing a separate policy subsystem may isolate responsibilities but add configuration, operational, and integration cost. Those are engineering tradeoffs, not missing search results.

A change can also be correct in its final state and unsafe during rollout. If a server starts requiring a field before old clients send it, the final API design may be coherent while the transition breaks users. An **intermediate compatibility state** is one of these temporary combinations: old clients/new server, new clients/old server, partially backfilled data, or multiple application versions using the same schema. Planning verification before implementation makes the intended compatibility and failure properties explicit, rather than choosing convenient tests after the code exists.

Consider six increasingly strong artifacts:

| Artifact | What it adds | What it still cannot establish |
| --- | --- | --- |
| Generic model checklist | Plausible tasks based on general experience | That the repository contains the assumed endpoints, callers, or schema |
| Repository-aware plan | Actual filenames and relevant components | That citations support each conclusion or important consumers were covered |
| Evidence-grounded plan | Inspectable observations, producer authority, qualified claims | That every interpretation or future behavior is correct |
| Constraint-aware strategy | Explicit preservation requirements, rules, and tradeoffs | That all consequential constraints were supplied or understood |
| Structured dependency-aware decision artifact | Machine-readable alternatives, changes, task graph, checks, obligations, revision identity | That encoded dependencies are sufficient or the implementation has succeeded |
| Executed and verified implementation | Actual changes plus observed assertions against acceptance criteria | Universal correctness beyond the tested and observed scope |

Stages 17–18 deliver machinery for the fifth category and preserve the distinction from the sixth. They do not turn a plausible proposal into proof.

### 1.2 What the earlier intelligence could already establish

Stage 13 supplies entities, declaration identities, verified rendered facts, relationships, and coverage. Stage 14 adds module/API architecture and owner-declared rules. Stage 15 adds modeled execution relationships, conditions, continuations, and bounded trace verdicts. Stage 16 compares supported changes, follows property-specific consequences, and distinguishes exposure, findings, static test signals, and verification gaps.

Those capabilities answer different analytical questions. A client may be linked to a route without consuming its changed response field. A reachable guard does not establish deployed tenant isolation. A signature comparison can establish a supported binding consequence without deciding whether the developer should preserve a default or version the interface. Stage 17 organizes these observations into a proposed engineering strategy; Stage 18 supplies a controlled, reusable observation interface for it. [Semantic model][D-semantic], [Architecture Intelligence][D-arch-intel], [Stage 15 explainer][D-stage15], [Stage 16 explainer][D-stage16]

### 1.3 Functions, APIs, tools, and agents

An ordinary Python function receives values and returns a value or raises an exception. An API endpoint exposes an operation through a transport such as HTTP. An AI **tool** exposes a named, described, structured capability that a tool-using application can discover and invoke. A single capability may call several functions and be reachable through both HTTP and CLI.

For example, a trusted function can read a verified file window. A tool contract says which selector and line counts are acceptable, which project/snapshot owns the file, how authority is checked, and what result and failure shapes mean. Merely exposing `open(path)` or `subprocess.run(command)` would give a caller much broader authority.

**Structured function calling** means representing an operation with a name and schema-shaped arguments, rather than asking a model to emit executable Python. A **registry** associates identities with contracts and trusted handlers. A **dispatcher** resolves a request and enforces its controlled execution path. An **invocation** is the submitted request occurrence. An **observation** is the handler's data, authority, evidence, gaps, and resource accounting. An **execution receipt** records what happened to that invocation; an unavailable receipt can record that no execution attempt occurred. **Capability authorization** determines whether the caller is allowed to use a particular bounded operation in this context.

An autonomous agent repeatedly decides what to do and acts through tools according to its runtime. These stages do not implement a general autonomous agent. The model receives no tool execution authority. BuildLens deterministically acquires evidence, optionally accepts structured follow-up questions, and allows at most two explicitly authorized generation calls. Having tools and a model does not make the system an unrestricted agent.

BuildLens already had application services, API routes, and CLI commands. It needed a native tool boundary to standardize schema validation, scope, deadlines, evidence, error outcomes, and receipts across those capabilities. Combining the milestones let planning become a real consumer of that boundary while keeping independent tool use possible. Planning depends on tool contracts and dispatch; the dispatcher does not depend on the planning workflow. [Tool contracts][S-tools-domain], [dispatcher][S-tools], [composition][S-runtime]

<a id="s2"></a>
## 2. Complete combined architecture

### 2.1 The modular monolith and its real module boundaries

React/Vite, FastAPI, Typer, the application services, and PostgreSQL remain one modular application architecture. There is no separate planning microservice, reasoning server, registry daemon, or agent process. Ports-and-adapters means the application describes needed capabilities while infrastructure constructs implementations such as SQLAlchemy stores, secure readers, Git access, and model adapters. [Blueprint][D-blueprint], [architecture][D-architecture]

```mermaid
flowchart TB
  UI[React Plan Workspace] --> API[FastAPI planning routes]
  CLI[Typer plan commands] --> P[Planning application]
  API --> P
  P --> AC[Acquisition]
  P --> RE[derive and assess]
  RE --> SEQ[sequence and graph algorithms]
  P --> DBP[Plans port]
  DBP --> SQL[SqlAlchemyPlans]
  SQL --> PG[(PostgreSQL)]
  AC --> DIS[Dispatcher]
  TOOLAPI[Tool API and CLI] --> DIS
  DIS --> SRC[SourceTools]
  DIS --> GIT[GitTools]
  DIS --> INT[IntelligenceTools]
  SRC --> INV[ToolInventory and supervised reader]
  GIT --> COPY[Private bounded Git metadata copy]
  INT --> OLD[Existing retrieval semantic architecture flow impact services]
  INT --> IDX[IndexedRelationships]
  IDX --> PG
  INV --> PG
  DIS --> REC[Retained tool receipts]
  REC --> PG
  P --> OUT[CanonicalOutbound and OutboundGate]
  OUT --> GEN[StructuredGenerator adapter]
  GEN --> PROVIDER[Configured provider]
```

The graph shows real class/module responsibilities. `derive`, `assess`, and `sequence` are functions, not independently deployed services. Provider preview, leases, candidate confirmation, replay, and publication are logical responsibilities within `application/planning.py`. There is no separate general constraint solver, natural-language truth checker, or test executor behind the boxes.

### 2.2 Native Tool System

```mermaid
flowchart LR
  C[API CLI or planner] --> S[Scope and Work]
  S --> D[Dispatcher.invoke]
  R[Runtime-created Tool definitions] --> D
  R --> DESC[Descriptor and JSON schemas]
  D --> A[Authority checks and semaphore]
  A --> H[Trusted registered handler]
  H --> O[Observation]
  O --> V[Typed result validation and screening]
  V --> F[Receipt and result digests]
  F --> STORE[ToolInventory.retain]
  STORE --> RESULT[Result envelope]
```

Discovery returns descriptors derived from the same definitions used by dispatch. The process-local semaphore bounds active invocations. Authority and receipt retention use infrastructure callbacks; the dispatcher imports neither SQLAlchemy nor FastAPI. The registry contains exactly twelve definitions, eleven with handlers.

### 2.3 Objective to structured plan

```mermaid
flowchart TD
  I[Intent and request UUID] --> CR[Create durable checkpoint]
  CR --> PRE[Prepare deterministic evidence]
  PRE --> BRIEF[Inspectable local brief]
  BRIEF --> LOCAL[Submit local Draft]
  BRIEF --> PR[Preview canonical provider payload]
  PR --> CONF[Developer confirms digest]
  CONF --> MOD[Structured generation]
  MOD --> VALID[Validate and accept Draft]
  LOCAL --> VALID
  VALID --> CAND[Optional candidate confirmation]
  CAND --> NATIVE[Native retained Impact report]
  NATIVE --> DER[Recompute obligations checks and assessment]
  VALID --> DER
  DER --> PUB[Revalidate consumed evidence and publish]
  PUB --> REV[Immutable Revision]
```

Local preparation is useful without a provider. Submission and generated drafts converge on `_accept_draft`; neither path can inject authoritative native facts merely by claiming them. Candidate analysis is a separately confirmed branch. Publication can retain a qualified brief even without a recommendation.

### 2.4 Tools and earlier intelligence

```mermaid
flowchart LR
  A[Acquisition] --> T[Native analytical tools]
  T --> RET[Stages 5–9 retrieval and context]
  T --> SEM[Stage 13 catalog facts]
  T --> ARCH[Stage 14 selected architecture rows and rules]
  T --> FLOW[Stage 15 relationships or admitted full trace]
  T --> IMP[Stage 16 entity or confirmed candidate analysis]
  RET --> E[Evidence and source-free projections]
  SEM --> E
  ARCH --> E
  FLOW --> E
  IMP --> E
  E --> D[Planning derive and assess]
```

These are adapters to existing producers, not duplicate semantic/flow/impact engines. The scoped `_rule_result` is a planning-side evaluator over selected architecture observations; it is not the full native whole-graph conformance engine. `IndexedRelationships` reuses native stored graph loaders and evidence verification but has its own bounded query paths. This distinction matters when interpreting scoped satisfaction.

### 2.5 Deterministic, model, and developer responsibilities

```mermaid
flowchart TB
  DEV[Developer] --> INTENT[Explicit requirements constraints and baseline]
  INTENT --> DET[Deterministic acquisition and checks]
  DET --> MODEL[Bounded structured synthesis]
  MODEL --> DRAFT[Untrusted Draft]
  DRAFT --> CHECK[Reference validation obligation integration task checks]
  CHECK --> CHOICE[Qualified recommendation and decisions]
  DEV --> GRANT[Provider and candidate confirmations]
  GRANT --> MODEL
  CHOICE --> APPROVE[Developer approves revision digest]
```

The deterministic part can validate encoded references, graph constraints, selected native observations, and a finite fragment of proposed dependency rules. The model proposes alternatives, rationale, risk wording, task decomposition, and evidence questions. The developer supplies intent and consequential authority. An approval does not retroactively establish the truth of every interpretation.

### 2.6 Interfaces

```mermaid
flowchart LR
  B[PlanPage] --> PC[frontend api planning client]
  PC --> HTTP[planning_routes]
  TY[cli planning commands] --> RT[PlanningRuntime]
  HTTP --> RT
  RT --> P[Same Planning instance per runtime]
  RT --> D[Same Dispatcher]
  P --> ST[Same revision store]
  ST --> EXP[Canonical revision bytes]
  EXP --> B
  EXP --> TY
```

API and CLI share application implementations. The browser offers a projection of them, not a separate planner. Its canonical JSON download comes from the same revision store as CLI export. There are interface differences, detailed in §19.

<a id="s3"></a>
## 3. Complete file-by-file implementation walkthrough

### 3.1 How to navigate the source

The inventory below distinguishes new milestone files (**N**), significantly modified existing files (**M**), and unchanged dependencies (**U**). N/M refers to the milestone relative to the committed base, not to changes made by this explanation task. All paths are repository-relative in the tables; the source index supplies absolute clickable links for the principal files. Responsibilities described in later sections are linked back to these files rather than repeated as disconnected filenames.

### 3.2 Domain contracts and algorithms

| Exact path | Status | Responsibility, contracts, callers, and invariants |
| --- | --- | --- |
| `backend/src/buildlens/domain/tools.py` | N | Pydantic `Contract` forbids extra fields. `Descriptor`, `Evidence`, `Receipt`, `Result`, argument classes, and result classes define the version-1 wire boundary. Used by runtime, dispatcher, adapters, routes, CLI, and planner. Typed outer records coexist with deliberate `Json` interiors for native analytical payloads; this is not a fully closed schema for every nested native finding. No I/O occurs here. |
| `backend/src/buildlens/domain/planning.py` | N | `Intent`, `Requirement`, `Predicate`, `Assertion`, `ProposedChange`, `Task`, `VerificationCheck`, `Obligation`, `Strategy`, `Draft`, and `Revision`; `obligation_id` and `sequence`. Called by application orchestration/reasoning and persistence. Owns plan shape and finite task-state consistency independent of providers, database, and HTTP. IDs/lengths/counts are bounded. |
| `backend/src/buildlens/domain/architecture_graph.py` | U | `Graph`, iterative Tarjan `strongly_connected_components`, and `cyclic_components` are reused by `sequence`. `Graph` deduplicates parallel endpoint pairs and sorts adjacency. Cyclic component helper returns multi-node SCCs; singleton self-loops are not included by that helper. |
| `backend/src/buildlens/domain/source.py` | U | Canonical `digest`, source decoding, screening, reader/producer versions. Used throughout identities and disclosure checks. A consistency hash is not a keyed signature or a semantic verifier. |

`domain/planning.py` is the first place to learn what a plan can express. `Task.obligations` is only a list of associations; the corrected code requires concrete `Task.verification` entries before a critical obligation is considered planned. `Predicate.key()` deliberately excludes `value`: alternative values for the same kind/target/property/scope can therefore be compared for contradiction. [Planning domain][S-plan-domain]

### 3.3 Application: tools and acquisition

| Exact path | Status | Public behavior and architectural role |
| --- | --- | --- |
| `backend/src/buildlens/application/tools.py` | N | `ToolError`, immutable `Work`/`Scope`, mutable `Observation`, frozen generic `Tool`, screening functions, and `Dispatcher`. Receives authority/retention callbacks and semaphore rather than constructing infrastructure. `invoke` owns resolution, child budget, handler execution, authority recheck, result validation, screening, hashes, and receipt retention. `discover` validates scope before exposing definitions. |
| `backend/src/buildlens/application/tool_sources.py` | N | `Inventory`/`Reader` protocols, `safe_locator`, `root_identity`, `SourceTools`. `bytes` performs a complete bounded secure read, verifies exact fingerprint, decodes and screens before excerpting. `list_files`, `read_file`, and `search_text` turn admitted inventory into observations. Called by registered handlers, Git observation, candidate resolution, and historical replay. Unsupported source states produce codes and consumed-byte accounting. |
| `backend/src/buildlens/application/tool_intelligence.py` | N | `RelationshipReads` port, `IntelligenceTools`, `dependencies`, `_bounded_keys`, `_rule_result`. Adapts retrieval, catalog, architecture, flow, and impact. `verify_relationships`, `verify_consumed_projections`, and `impact_projection` preserve/recheck selected native authority. It does not create upstream graphs. Detailed paths are in §5, §7, and §15. |
| `backend/src/buildlens/application/plan_acquisition.py` | N | `_query_terms` and `Acquisition.invoke/prepare/supplement`. Owns deterministic acquisition order, successful-recipe deduplication, budgets, evidence IDs, metadata projections, receipt links, native dependency capture, and the one supplemental pass. Consumes `PlanState`, `Dispatcher`, `Work`; mutates checkpoint data, not target files. |
| `backend/src/buildlens/application/plan_state.py` | N | Durable `Pending`, `Candidate`, `PlanState`, and `Plans` protocol. Separates mutable work checkpoint from immutable published `Revision`. Stores counters, lease fence, provider activity, candidate digests, consumed evidence, and draft. The application owns their semantics; SQLAlchemy implements storage. |

Important adapter sequences:

* `SourceTools.bytes`: validate locator → resolve snapshot root identity → require fingerprint for snapshot reads → open trusted reader → read under remaining deadline → close reader in `finally` → hash full bytes → compare expected fingerprint → decode → screen → return text, hash, and byte count. Errors after reading carry `bytes_consumed`.
* `IntelligenceTools.query_architecture`: select native run → resolve locator anchors with truncation probe → bounded directional pages → verify rows and evidence → construct node/edge projections → evaluate selected rules if requested → emit evidence handles, dependencies, frontier, and gaps.
* `Acquisition.invoke`: check cumulative budgets/deadline → reject repeated successful recipe key → dispatch → retain receipt ID/digest and resource totals → merge dependencies → deduplicate evidence → retain bounded source-free analytical projection and recipe. It does not claim a retrieval hit proves a requirement.

### 3.4 Application: planning and reasoning

`backend/src/buildlens/application/planning.py` (**N**) contains the `Planning` orchestration class and `PlanLimits`; it is intentionally a substantial shared workflow module. Its methods are:

| Routines | Inputs → outputs and actual processing |
| --- | --- |
| `create`, `_validate_intent` | Project, `Intent`, request UUID → durable checkpoint view. Screen fields, require unique requirement IDs and developer-explicit input origin, validate locator scope, bind normalized input digest. Store validates project/snapshot existence. |
| `revise` | Existing plan, parent revision, replacement intent, generation request UUID → fresh working checkpoint. Requires current parent and no unexpired active writer; repeated generation ID must have identical intent. Preserves historical revisions; reacquires evidence rather than copying a source archive. |
| `view`, `get` | State → source-safe JSON view with derived obligations, assertions, checks, assessment, order, effective expiry, and provider-enabled flag. Derivation is recomputed, not trusted from model labels. |
| `_claim`, `_claim_async`, `_same_lease` | Phase/confirmation admission → state, shared `Work`, start time. Claim process-local slot then transactional lease; reclaim expired lease conservatively, invalidate pending preview, charge elapsed active time, fence generation/expiry/cancellation. Async claim shields admission cleanup. |
| `_thread`, `_finish`, `cancel` | Work/resource ownership → finished checkpoint or cancellation state. Await blocking work after signalling cancellation. `_finish` validates lease/authority and optionally inserts revision in the same transaction; always releases process-local accounting. Cancel sets durable state and local event, retaining the live fence until its owner finishes. |
| `prepare` | New checkpoint → local brief. Capture manifest/policy, acquire evidence, retain gaps, finish as prepared. It does not call the synthesis provider. |
| `submit_draft`, `_validate_draft`, `_accept_draft` | Untrusted `Draft` → screened, traceability-checked draft; normalize claim origins, sanitize model obligation provenance, invalidate stale candidate associations, construct supported proposals. Reference validation and consequence reasoning remain distinct. |
| `_candidate`, `confirm_candidate` | Exact hypothesis suggestion/confirmation → bounded `Candidate` or retained native Impact observation. Bind proposed change digests, artifact fingerprint, producer and baseline authority, exact operations; recheck before analysis. Optional preparation is limited to one selected file. |
| `preview`, `_outbound`, `_provider_schema`, `_prompt_projection` | Checkpoint → exact canonical payload preview. Rehydrate selected chunks, compute obligations, pack bounded content and strict output schema, capture configuration/evidence/nonce/digest. Preview makes no generation request. |
| `generate`, `_send` | Confirmed pending digest → at most one provider request for that grant and a validated next draft or qualified failure. Durable admission consumes pending state before sending. Poll cancellation/lease while awaiting provider; retain activity metadata, not arbitrary raw output. |
| `publish`, `_revalidate`, `_verify_consumed` | Prepared/draft checkpoint → immutable revision after evidence revalidation and deterministic checks. Qualify gaps/unknowns/critical omissions. Apply bounded brief fallback on revision overflow. Support retry of committed publication. |
| `read_revision`, `verify_revision`, `approve` | Retained IDs/digest → separate integrity/freshness/approval/evidence states. Explicit verification reopens consumed evidence; approval binds the revision digest and current captured authority. |

`backend/src/buildlens/application/planning_reasoning.py` (**N**) owns `derive`, `assess`, `change_digest`, `_native_match`, `_candidate_rule`, selector helpers, `_native_family`, and the `ASSERTIONS` family templates. It imports typed domain records, canonical hashing, and architecture selector primitives. It performs no database/provider/source I/O. The planner calls it for views, prompt preparation, and publication. `derive` emits obligations, task order, checks, and authoritative/model-attributed assertions. `assess` classifies alternatives as incompatible, conditional, or eligible for review. Its finite applicability and template boundaries are taught in §8–13. [Planning service][S-planning], [reasoning][S-reasoning]

### 3.5 Infrastructure and persistence

| Exact path | Status | Responsibility, important routines, and failure boundary |
| --- | --- | --- |
| `backend/src/buildlens/infrastructure/planning_runtime.py` | N | `PlanningRuntime` constructs all twelve `Tool` definitions, `ToolInventory`, `SourceTools`, `GitTools`, `IndexedRelationships`, `IntelligenceTools`, `Dispatcher`, `SqlAlchemyPlans`, `Acquisition`, provider factory, limits, semaphores, event map and lock. `_native_errors` translates established analytical exceptions/SQL timeouts to safe tool codes. `planning_runtime` creates one lazy instance under a runtime lock. |
| `backend/src/buildlens/infrastructure/persistence/tool_inventory.py` | N | `current_authority`, `ToolInventory.snapshot/authority/files/file/retain/receipt`. Project-qualified snapshot lookup; admitted included nonignored files; locator keyset pages; retained receipt ownership and integrity checks. Active pointer map is explicit. Database statements are bounded. |
| `backend/src/buildlens/infrastructure/persistence/tool_relationships.py` | N | `bounded`, `IndexedRelationships.symbols/architecture_page/flow_page/anchors/trace_fits`, selected-edge verification, ancestry expansion. Indexed run/key access and native evidence validation without default whole-graph hydration. At most bounded ancestors, witnesses, edges, and trace preflight rows; unsupported/incomplete slices are explicit. |
| `backend/src/buildlens/infrastructure/discovery/tool_git.py` | N | `GitTools._capture_metadata`, `_capture_file`, `_validate_configuration`, `_observe`, `_changes`, `_blob`, `_call`; public `status`/`diff`. Pin directory descriptors, copy bounded metadata into a private temporary repository, use fixed Git operations, admit paths, optionally build screened hunks. All results are live advisory; no snapshot facts or planner access. |
| `backend/src/buildlens/infrastructure/persistence/planning.py` | N | `SqlAlchemyPlans`, `_configure`, `_verify`. Short row-locked transactions, idempotent create, scoped checkpoint changes, immutable payload insert, metadata histories, digest checks, authority-bound approvals, canonical export. No transaction spans developer waiting or provider inference. |
| `backend/alembic/versions/0022_engineering_plans.py` | N | Add four tables and two locator indexes; ownership uniqueness/FKs; predecessor `0021_impact_provenance`; refuse destructive downgrade when planning/receipt history exists. No target schema migration is performed. |
| `backend/src/buildlens/infrastructure/persistence/models.py` | M | ORM `EngineeringPlanRecord`, `EngineeringRevisionRecord`, `EngineeringApprovalRecord`, `ToolReceiptRecord`; matching snapshot ownership uniqueness and locator indexes. Relational ownership surrounds JSONB checkpoint/revision payloads. |
| `backend/src/buildlens/infrastructure/runtime.py` | M | Add lazy planning runtime lock/instance in `LocalRuntime`; pass optional Gemini inline-schema configuration through `semantic_generator`. Existing service factories are reused. |
| `backend/src/buildlens/core/config.py` | M | Add tool/plan settings and `semantic_inline_schema`. Runtime overrides semantic output limit and disables duplicate inline schema specifically for planning. Defaults remain settings, not measured optima. |
| `backend/src/buildlens/infrastructure/discovery/git.py` | M | `_git_output` gains selected executable, cancellation event, and private metadata arguments; tool calls use literal pathspecs and reduced PATH. Existing discovery wrapper still exists. Process group is terminated and waited on in cleanup. |
| `backend/src/buildlens/infrastructure/generation/semantic_gemini.py` | M | `GeminiSemanticGenerator` adds `inline_schema=True`; planning selects false so schema is not duplicated in text and structured response settings. Other callers retain previous default. |

### 3.6 Additive changes to reused services

| Exact path | Status | Change and compatibility |
| --- | --- | --- |
| `backend/src/buildlens/application/retrieval.py` | M | `search` and `context_candidates` accept optional keyword `deadline`; `_search` takes the earlier native/parent deadline. Existing callers omit it and retain normal behavior. |
| `backend/src/buildlens/application/context.py` | M | `ContextService.build` accepts `parent_deadline`, forwards retrieval budget, and uses the earlier context/parent deadline. Existing ranking and packing are reused. |
| `backend/src/buildlens/application/semantic_catalog.py` | M | `entity` adds `relation_limit=500` and `relation_after`; store port adds optional relation cursor. Default caller behavior is preserved. |
| `backend/src/buildlens/infrastructure/persistence/semantic.py` | M | `relations(..., after=...)` pages by relation ordinal. Continuation is run/direction qualified at the tool layer. |
| `backend/src/buildlens/application/flow_trace_service.py` | M | Optional `budget` callback propagates through cache cold load, trace computation, verification, and engine clock. Existing callers still use the original native path without it. |
| `backend/src/buildlens/infrastructure/persistence/flow.py` | M | `graph`, `verify`, and evidence verification accept optional budget; apply statement timeout and loop checks. This is deadline plumbing, not a new Flow engine. |

Unchanged important services include `application/architecture.py`, `application/architecture_rules.py`, `application/flow.py`, `application/impact.py`, `application/impact_properties.py`, `application/processing.py`, `application/outbound_gate.py`, and the semantic OpenAI/loopback adapters. The milestone uses their owning contracts. The source identity comparison to the old Stage 16 manifest now finds 24 changed files out of 448; seven differences were already recorded before this milestone. Therefore old full quality/performance results cannot simply be relabeled final-source results.

### 3.7 Product surfaces, tests, and records

| Exact path | Status | Responsibility |
| --- | --- | --- |
| `backend/src/buildlens/api/planning_routes.py` | N | Separate plan/tool routers; bounded body parsing; DTOs `Create`, `Revise`, `Confirm`, `ConfirmCandidate`, `Publish`, `Invocation`; service calls and outcome-to-HTTP mapping; explicit canonical export. |
| `backend/src/buildlens/api/main.py` | M | Register routers, extend local JSON/origin guards and `no-store` coverage to tools/plans. |
| `backend/src/buildlens/cli/planning.py` | N | Typer `plan` and `tools` groups, bounded JSON input, shared runtime, structured errors, nonzero tool failure status, canonical no-newline export. |
| `backend/src/buildlens/cli/main.py` | M | Register command groups. |
| `frontend/src/api/planning.ts` | N | Typed browser projections and functions for plan CRUD-like workflow, history, actions, verification, receipts, source inspection, canonical blob export. Types are narrower than the complete backend domain. |
| `frontend/src/components/plan/PlanPage.tsx` | N | URL scope, form and existing requirement editing, working/historical workspaces, preview, confirmation, publication, approval, cancellation, JSON draft input, downloads. `markdown` neutralizes untrusted punctuation in the readable export. |
| `frontend/src/components/plan/PlanDocument.tsx` | N | Strategy, Tasks, Verification, Findings tabs. Render assessments, dependencies, predicates, native consequences, claims, limitations, and evidence buttons. Dependencies are an ordered textual view, not a canvas graph editor. |
| `frontend/src/components/plan/PlanEvidence.tsx` | N | Exact retained observation, authority and receipt inspection; reopen processing chunk or verified Impact report; fingerprint-check source where available. Uses stale-safe hooks. |
| `frontend/src/App.tsx` | M | Lazy `/plan` route and navigation. |
| `frontend/src/api/client.ts` | M | Factor `requestResponse` so download can preserve exact response bytes; shared safe error handling retained. |
| `frontend/src/api/processing.ts` | M | Expose `processingChunk` for run-qualified retained source inspection. |
| `frontend/src/styles.css` | M | Plan workspace layout, forms, tabs, evidence panel, wrapping and source display. |
| `backend/tests/unit/test_planning.py` | N | Seven deterministic tests: dispatch/authority/unavailable execution, rollout/cycles, native candidate matching/claim attribution/omission, schema closure, concrete global verification, introduced cohorts, child deadline. |
| `backend/tests/integration/test_engineering_plans.py` | N | Six PostgreSQL integration cases: HTTP/candidate/history/tamper/export/scope; indexed reads/Git; two grants; Gemini/lease recovery; 910-file planning slice; populated migration preserving Impact. |
| `frontend/src/components/plan/PlanPage.test.tsx` | N | One focused regression for preserving requirement identity, soft hardness and extra baseline fields while revising an API-created retained intent. |
| `backend/scripts/planning_evaluation.py` | N | Eight synthetic fixture definitions, registration/freeze, common artifact projection, attempt parity checks, blinded packet, seal, independent-label scoring. Does not execute provider comparisons. |
| `docs/ENGINEERING_PLANNING.md` | N | Operation instructions, protocol, dated initial and correction verification records, explicit open qualifications. |
| `docs/ARCHITECTURE.md`, `CURRENT_STATE.md` | M | Add milestone/correction status; preserve historical records, including older chronological text superseded by newer detailed explainers. |

The final manifest and `/private/tmp/buildlens-plan-*` receipts are retained evidence outside version control. The review and approved consolidated plan are retained chats. No production code, existing documentation, tests, migrations, or evidence were edited to create this report.

<a id="s4"></a>
## 4. Native tools: concepts, dispatch, identities, and receipts

### 4.1 Turning an ordinary function into a controlled capability

An illustrative function `read_window(artifact, first_line, count)` can return text. To expose it safely, BuildLens does not advertise arbitrary Python callability. `Tool('read_file', ..., ReadArgs, FileText, sources.read_file)` binds one trusted handler to a named contract. A caller supplies JSON; `ReadArgs.model_validate` checks shape and bounds; the handler obtains the artifact through scoped inventory and reads it through the trusted reader. `FileText` validates the returned shape.

Serialization turns typed values into JSON bytes; deserialization reconstructs values from those bytes. Runtime validation checks values even when the caller is a CLI script or a model-produced draft. Dependency injection is how the runtime supplies handlers with existing services instead of letting them choose arbitrary infrastructure. Provider independence follows because none of these contracts requires a particular model SDK.

### 4.2 Descriptors and registry enforcement

`Tool.descriptor` builds a `Descriptor` with stable name, version `1`, description, effect, sensitivity, `project_snapshot` scope, availability and reason, timeout, caller list, authority dependencies, result-byte ceiling, cleanup text, argument/result JSON schemas, and variant effects. The registry is built once per `PlanningRuntime` from an explicit tuple-like input sequence. `Dispatcher` creates a private name→definition dictionary and rejects duplicate names with `ValueError`. There is no runtime registration endpoint, plugin loading, arbitrary handler lookup, or multi-version negotiation. A version other than 1 is unavailable as `UNKNOWN_TOOL_CONTRACT`.

It is fixed by application construction, rather than mathematically immutable memory: the private dictionary is not a frozen mapping, but no supported mutation API exists. Other subsystems receive the dispatcher from shared runtime composition.

Runtime enforcement is specific:

| Descriptor statement | Actual enforcement |
| --- | --- |
| Identity/version and availability | Lookup and version check; `handler is None` immediately rejects unavailable tools. |
| Argument/result schemas | Pydantic validation against registered classes. Nested analytical `Json` fields remain open typed JSON, with native verification supplying meaning. |
| Caller list | Public transports construct `api`/`cli`; planner constructs `plan`; dispatch explicitly denies `live_read` to `plan`. It does not run a separate generic authorization policy over every descriptor field. |
| Project/snapshot authority | Initial authority callback plus handler ownership checks and before/after dependency comparison. |
| Timeout and result bytes | Child deadline, cooperative handler/native enforcement, post-handler child checks, result/receipt byte ceilings. |
| Effect/variant classification | Descriptive plus explicit handler/confirmation branches. Hypothesis writes require the planner's confirmed callback; declaring a variant is not itself authorization. |
| Sensitivity/cleanup text | Metadata describing the implementation; screening and cleanup occur in dedicated code. No separate sensitivity policy interpreter or cleanup executor reads these strings. |
| Prerequisites | Enforced in concrete handlers: admitted bytes, current native runs, supported Git layout, confirmed candidate, etc. There is no descriptor field expressing a universal prerequisite DSL. |

### 4.3 Actual dispatch order

The real order differs from a generic idealized dispatcher. `invoke` calls authority **before constructing a receipt and before its main try block**. Foreign/missing snapshot authority can fail with a source-free transport error and no retained invocation receipt. Inside the main block it checks parent work, resolves tool/version, denies planner live reads, checks availability, acquires a slot, validates arguments, computes request digest, constructs child work, checks the inventory cache, and invokes the trusted handler or narrowly allowed confirmed-hypothesis callback.

After the handler it records source bytes, checks the child deadline, reloads authority, compares common authority and consumed dependencies, validates the result class, screens serialized and individual field values, attaches gaps/evidence, limits result and receipt bytes, checks deadline again, computes result digest, and optionally caches inventory. It releases the slot in `finally`, computes elapsed time and receipt integrity digest, retains the receipt, and returns the envelope. Receipt persistence can itself fail; a successful handler is not a guarantee that a receipt transaction will succeed. [Dispatcher][S-tools]

```mermaid
sequenceDiagram
  participant C as Caller
  participant D as Dispatcher
  participant A as Authority callback
  participant H as Registered handler
  participant N as Native reader or service
  participant R as Receipt store
  C->>D: scope name version arguments Work
  D->>A: resolve project and snapshot
  A-->>D: manifest policy active pointers
  D->>D: resolve allowlist and availability
  D->>D: acquire slot and validate arguments
  D->>D: normalize hash and child deadline
  alt inventory cache hit
    D->>D: reuse observation and producing attempt
  else actual attempt
    D->>H: typed args and child Work
    H->>N: bounded scoped operation
    N-->>H: verified or qualified native data
    H-->>D: Observation
  end
  D->>D: check child deadline
  D->>A: recheck common and consumed authority
  D->>D: validate result screen and bound output
  D->>D: attach evidence compute result digest
  D->>D: release slot
  D->>R: retain integrity-bound receipt
  R-->>D: committed
  D-->>C: Result data receipt complete
```

The receipt is created even for most admitted-scope failures. The unavailable check precedes argument normalization: `run_test` with `{}` returns the deliberate unavailable code, not a missing-selector validation error, and has no attempt ID.

### 4.4 Outcomes and partial observations

`Outcome` is exactly `completed`, `invalid`, `unavailable`, `denied`, `conflict`, `busy`, `timeout`, `cancelled`, `integrity_failed`, or `failed`. There is no separate tool outcome named `partial`: a completed observation with gaps has `Result.complete=false`.

Unknown tool/version is unavailable; malformed arguments are invalid; forbidden live planner access is denied; an authority race is conflict; no slot is busy; parent/child deadline is timeout; event cancellation is cancelled; native provenance failures can be integrity-failed; invalid handler result is failed. Safe handler exceptions become `TOOL_OPERATION_FAILED`. The source is not returned in error messages. Pydantic checks are schema validation, not proof that returned facts are semantically correct.

### 4.5 Identity equations and examples

Let `H(x)` be `domain.source.digest(x)`: SHA-256 of UTF-8 JSON with sorted keys, compact separators and `ensure_ascii=False`.

* **Invocation ID:** new UUID for each admitted-scope request occurrence; also the retained receipt row ID.
* **Normalized request digest:** `H([name, version, common_authority, normalized_arguments])`, where common authority contains project, snapshot, manifest and policy. Pydantic defaults are included. Caller and later-discovered upstream dependencies are not part of this digest.
* **Attempt ID:** new UUID when actual handler/callback work begins. Validation or unavailable rejection has none.
* **Producing attempt ID:** on supported cache reuse, points to the original attempt; the cache-hit invocation has no new attempt.
* **Result digest:** `H([name, version, full_receipt_authority, payload, gaps])`. Producer dependencies and qualifications can distinguish observations with the same common request digest.
* **Evidence identity in planning:** `e-` plus the first 20 hexadecimal characters of `H([kind, key, evidence_digest, evidence_authority, snapshot])`.
* **Receipt integrity digest:** `H(receipt_without_integrity_digest)`. There is no separate receipt UUID beyond invocation identity.

For an illustrative repeated `list_files({limit:25})`, the first call has invocation I1 and attempt A1. The second call in the same runtime, under the same nonempty manifest, can have invocation I2, no attempt, and `producing_attempt_id=A1`, with the same request/result digest. The private cache holds at most 32 inventory observations. Restarting the process loses that cache. A repeated `read_file` or analytical request is not a generic cache hit; it normally gets another attempt. Planning additionally avoids repeating a successful acquisition recipe, but that skip creates no new tool receipt.

Changing snapshot ID changes normalized request identity even if file bytes match. Changing an analytical active pointer may leave common request identity unchanged but changes or conflicts with the full observation authority. A receipt identifies the occurrence, outcome, authority and committed result hash. It cannot reconstruct transient text, prove a natural-language claim, establish complete repository coverage, or prove target code ran. All hashes are consistency mechanisms in the local trust model, not protection against a database administrator rewriting every related record.

<a id="s5"></a>
## 5. Every registered tool

All twelve tools have contract version **1** and project/snapshot scope. All use dispatcher screening, receipt retention, byte limits, and authority rechecks. Unless stated otherwise, available tools allow `api`, `cli`, and `plan`. Ordinary timeout is 8 seconds; retrieval is 18 and impact is 15. Side effects below distinguish writes to BuildLens-owned evidence from target repository writes. The latter are absent. [Registry][S-runtime], [argument/result contracts][S-tools-domain]

### 5.1 Repository observation

| Tool | Arguments → result | Execution, authority, coverage and failures |
| --- | --- | --- |
| `list_files` | `InventoryArgs`: `prefix=''`, `after=''`, `limit=25` (1–100), optional `fingerprint_status`; → `InventoryPage` of id/locator/stable identity/fingerprint status/size plus `next` | `SourceTools.list_files` → `ToolInventory.files` queries included nonignored file inventory with C-collated keyset paging and limit+1. Requires owned completed snapshot, not current file bytes. No source read. `INVENTORY_PAGE_LIMIT` and `INVENTORY_INCOMPLETE` qualify coverage. Only tool with dispatcher observation cache. |
| `read_file` | `ReadArgs`: exactly one nonempty `locator` or `artifact_id`, `start_line=1`, `lines=80` (max 400); → `FileText(locator,start_line,end_line,text,digest)` | Scoped artifact lookup → complete bounded secure read → exact snapshot fingerprint → decode/screen whole file → slice line window. `artifact` evidence uses matching-byte replay. Line out of range, missing fingerprint, unavailable bytes, source change, unsafe locator, encoding/screen rejection are explicit. Hash is full raw-file bytes, not excerpt hash. |
| `search_text` | `TextArgs`: literal `query`, prefix/after/limit, `max_files=40` (max 100), optional same-file resume locator/line/column; → `TextPage` of locator/line/column/digest/artifact with next/frontier | Stable admitted inventory scan; fingerprint-check each full bounded file; Python `str.find` per line finds nonoverlapping occurrences. Newline query is rejected. Tracks bytes, deadline, file/hit limits and unavailable/skipped inputs. Cursor can resume inside a file, avoiding dropped matches at a page boundary. Result has match identities but does not attach an artifact `Evidence` handle for every hit; its retained receipt cannot recreate arbitrary transient matches. |
| `search_symbols` | `SymbolArgs`: literal substring `name`, optional kind/prefix, after cursor and limit; → `SymbolPage` of declaration UUID/name/qualified name/kind/locator/span/state digest | `IntelligenceTools.symbols` → indexed current structural declaration query with `icontains(..., autoescape=True)`. “Literal” means SQL wildcard characters are escaped; matching is case-insensitive substring, not declaration-name equality. Cursor `locator|UUID`; invalid cursor fails. Authority depends on structure. Declaration evidence replay is `recompute`; ambiguity remains multiple rows. |

`read_file` does not weaken source access for a small requested window: a million-line file still has to fit the full read limit and pass full screening. Search completeness applies only to the admitted searched frontier. Unindexed, excluded, unsupported, stale, or exhausted material cannot be inferred absent from zero matches.

### 5.2 Live Git observation

`git_status(GitArgs)` and `git_diff(DiffArgs)` return `GitResult(head,index_observation,items,omitted,hunks)`. Arguments have prefix and limit (default 50, max 100); diff additionally requires `mode='staged'|'unstaged'` and accepts a selected locator. Only API and CLI can use them; the planner is denied because live worktree authority is different from snapshot authority.

Both call `GitTools._observe`, capture bounded private metadata, validate configuration, resolve SHA-1 HEAD, run fixed NUL-delimited status or name-status operations, and filter each path through admitted inventory. Omitted paths are reported categorically. Optional hunks are generated locally for one admitted file: staged compares HEAD blob to index blob; unstaged compares index blob to twice-read current bytes. Hunks use at most 16,384 bytes per blob and at most 250 newlines per side. Rename detection, submodule recursion, external diff and textconv are disabled.

Every successful result carries `LIVE_GIT_ADVISORY`; thus it is qualified even if all displayed paths are known. No native snapshot evidence handles are attached. Hunks are transient. Unsupported layouts/configuration, bounded metadata exhaustion, missing HEAD, binary/sensitive blobs, changing input and incomplete Git output have explicit failure/gap codes. Temporary copied metadata is cleaned up. These tools observe repository state; they do not commit, reset, checkout, fetch, or modify source. See §17 for the confinement details. [Git tools][S-git]

### 5.3 Retrieval, semantic, architecture, flow, and impact

| Tool | Typed request/result and actual path | Completeness, authority and side effects |
| --- | --- | --- |
| `retrieve_knowledge` | `RetrieveArgs(query, mode='lexical', ranking='retrieval_order', locator?, limit=8≤20)` → `KnowledgePage` with source text, chunk ID/hash/span, retrieval/rerank rank and symbol. Uses `RetrievalService.search`, or `ContextService.build` and `verify_result` for local cross-encoder ranking. | Depends on processing and, where used, embeddings. Emits native chunk handles. Window/reranker states qualify results. No synthesis model call; local query embedding/reranking may require configured local workers. No automatic unrecorded mode switch here; planner fallback is a separate invocation. |
| `inspect_entity` | `EntityArgs(key,limit=25≤100,direction='both',after?,catalog?)` → `CatalogResult(entity,facts,relationships,cursors)`. Calls existing `SemanticCatalogService.entity` with relation limit+1. Only verified facts become tool fact rows/evidence. | Depends on catalog. Subsequent pages require explicit direction and catalog run; `after` with `both` or no catalog is invalid. Fact text, verification and renderer survive in projection. Neighborhood truncation yields `CATALOG_RELATION_LIMIT`. Missing/stale catalog and integrity failure are distinct. No catalog is automatically built. |
| `query_architecture` | `ArchitectureArgs(keys[1..12], direction='both', limit=25≤50, depth=1≤2, view='dependencies'|'api'|'rules', rule_version?)` → `Relationships(nodes,relationships,rules,frontier,trace=null)`. Uses native run selection plus indexed pages and selected evidence verification. | Depends on architecture/catalog; default rule selection also captures latest rule version. Nodes include digests/coverage/parents; edges preserve tier/class/status/conditions/basis. Rules use selected-edge scope, not whole-graph conformance. Truncation/unknown edges/incomplete run are qualified. No whole graph is built or rebuilt. |
| `trace_flow` | `FlowArgs` shares keys/direction/limit; depth up to 24; view `relationships` or `trace`. Relationships use indexed Flow pages, max depth two. Trace requires one entry and explicit in/out; delegates to `FlowTraceService.trace` with `TraceQuery`, max 40 hops, selected fanout, inherited budget. | Depends on Flow, Flow evidence, Architecture and catalog. Relationship results always carry `RELATIONSHIPS_WITHOUT_EXECUTION_VERDICTS`; HTTP links add independent-evaluation caveat. Full trace preflight refuses >20,000 nodes or edges. Full native trace is returned in `trace`; it has recompute evidence, not a pinned trace retained automatically by planning. |
| `analyze_impact` | `ImpactArgs(mode='entity'|'retained'|'hypothesis',entity?,report?,proposal?,confirmation?)` → `ImpactResult(mode,status,report_digest,candidate_digest,changes,findings,tests,verification_gaps,verification,frontier,preparations,comparisons)`. Uses established `ImpactService`. | Entity analysis is baseline exposure and recompute-only. Retained report lookup enforces old snapshot and independently verifies native report. Hypothesis is a distinct `buildlens_write` variant accessible only through planner-confirmed callback; standalone request is denied. Native results retain `impact.v5`/syntax authority and gaps; bounded projections flag truncation. Hypothesis can prepare selected BuildLens evidence and save a native report, never modify target source. |

Entity exposure is not an arbitrary candidate prediction. Retained mode can reopen an already saved supported report. Hypothesis arguments alone are not executable authority: only `Planning.confirm_candidate` can supply the confirmed callback recognized by dispatch. Native failures map to unavailable, busy, timeout, cancelled, conflict or integrity states as appropriate. [Analytical adapters][S-intelligence]

### 5.4 Retrieval modes are different observations

Exact retrieval resolves literal declaration/qualified-name/locator identities under the established Stage 8 policy. Lexical retrieval searches indexed normalized terms with PostgreSQL's simple full-text configuration; a multi-term query can require all terms in one indexed group. Semantic retrieval ranks compatible embeddings by conceptual similarity. Hybrid combines bounded lexical and vector candidates using the established reciprocal-rank fusion policy. Local cross-encoder reranking rescoring is optional through Stage 9 context construction.

These are distinct from `search_text`'s exact literal line scan. A lexical miss can result from normalization, chunk boundaries, field grouping or query terms. A semantic miss can result from ranking and finite candidate windows. Neither proves a string or behavior absent. Even an exhaustive literal scan of admitted bytes proves only the absence of that literal in that exact searched scope, not absence of equivalent behavior.

### 5.5 `run_test`: approved and explicit unavailability

The registered request class is `TestArgs(profile_id, selectors[1..30], authorization: UUID)`. Project and snapshot are supplied in `Scope`, not as duplicate argument fields. The reserved result class is `TestResult(profile_id,outcome='passed'|'failed'|'interrupted',process_exit?)`.

The registration has effect `target_execution`, `handler=None`, and reason `ISOLATED_EXECUTION_UNAVAILABLE`. Discovery says unavailable. Dispatch returns an unavailable receipt with no attempt and no target process. The result class describes a reserved future interface; no returned passed/failed test result can originate from this registration today.

Running a repository's tests imports and executes its code, fixtures, plugins, subprocesses and setup logic. That code can write files, use credentials, access networks or alter databases. BuildLens's trusted parse/read worker executes BuildLens-owned parsing logic over repository text; it is not an arbitrary target-code sandbox. The explicit owner decision defers execution until an appropriate isolation boundary exists. This report neither designs nor implements that boundary. [Approved R5][E-refinements], [registry][S-runtime]

### 5.6 Delivered tool capability matrix

| Capability | Available | Planner caller | Target mutation/execution | Qualification |
| --- | --- | --- | --- | --- |
| Inventory, source window, literal search | Yes | Yes | None | Admitted snapshot scope; matching current bytes needed for source |
| Structural symbol search | Yes | Yes | None | Current supported declaration evidence; recompute replay |
| Live status/diff | Yes, supported layouts | No | No source mutation | Advisory live authority, transient hunks, strict layout limits |
| Retrieval/context | Yes when prerequisites available | Yes | None | Indexed/candidate/context windows; optional local ML availability |
| Semantic entity/facts | Yes with catalog | Yes | None | Verified facts and paged neighborhood |
| Scoped architecture/rules | Yes with native run | Yes | None | Selected scope; incomplete results remain undetermined |
| Scoped flow | Yes with native run | Yes | None | Relationships, not execution verdicts |
| Full native flow trace | Admitted bounded graph | Yes through tool contract | None | Native trace qualifications and recompute replay |
| Entity/retained Impact | Yes within native scope | Yes | BuildLens report reads/computation | Exposure versus property consequences distinguished |
| Confirmed candidate Impact | Yes, existing supported operations | Confirmation workflow | BuildLens preparation/report persistence only | Single-file candidate; qualified static analysis |
| Test execution | No | No executable handler | Zero target execution | Owner-approved deferral |

<a id="s6"></a>
## 6. Engineering intent and requirement intelligence

### 6.1 Interpretation involves obligations and authority

“Introduce tenant-aware authorization without disrupting existing users or weakening the existing security model” contains several different concerns. Tenant checking is functional behavior. Preserving old clients is compatibility. Avoiding a weaker boundary is security. Maintaining latency or operability could be non-functional requirements, but the sentence does not specify exact thresholds. Existing user-to-tenant data may be incomplete. An owner may prohibit a new service or require a particular architectural layer. These cannot all be discovered by matching the word “tenant.”

The implementation does not claim perfect intent inference. The owner enters the objective and may enter structured requirements and constraints. `Intent` preserves the original objective string, selected snapshot, requirement/constraint lists, explicit paths/symbols, baseline predicates, retained report IDs, retrieval mode and ranking policy. `Requirement` contains ID, text, hard flag, family, and origin. The six families are interface, API, database, architecture, security, and other. [Intent contracts][S-plan-domain]

The domain permits origin labels `developer_explicit`, `inferred`, and `recommendation`, but `_validate_intent` only admits `developer_explicit` for inbound requirements/constraints. A submitted object cannot impersonate a separately established inference channel by selecting another origin. Generated interpretations belong in the draft, assertions, assumptions and decisions. Known developer assertions mean “the developer requires this,” not “the repository already satisfies this.”

### 6.2 Actual normalization

Normalization is Pydantic parsing/defaults/bounds, screening, unique requirement-ID checking, allowed-origin checking, safe locator validation, and canonical digesting. The browser trims objective and line entries, parses optional `family | text` prefixes, and assigns UUID-based requirement IDs. Newly entered browser requirements are hard by default. Existing requirements retain ID, family, hardness and extra intent fields during revision.

There is no initial LLM request that silently converts an arbitrary objective into a complete authoritative requirement set. Model-assisted interpretation occurs in `Draft`: proposed changes, rationales, assumptions, claims, decisions, risks, tasks and follow-up questions. `ProposedChange.requirements` and `Task.requirements` must refer to submitted IDs. `Draft` cannot replace `Intent` or approve its own assumptions. [Intent validation][S-planning], [browser form][S-page]

An illustrative explicit entry is:

```json
{
  "id": "tenant-isolation",
  "text": "A user must not read or change another tenant's orders",
  "hard": true,
  "family": "security",
  "origin": "developer_explicit"
}
```

The source does not include dedicated `acceptance_conditions`, `applicability_expression`, `architectural_rule`, or `environment_unknowns` fields on `Requirement`. Acceptance properties are expressed through text and concrete verification checks; state applicability is encoded by `Predicate` target/property/scope; unresolved environmental conditions can be assumptions, decisions, risks and gaps. Owner architecture rules come from the existing versioned Architecture rules service, not from arbitrary repository prose. Observed conventions are evidence or model interpretations, not automatically hard owner policy.

### 6.3 Ambiguity and decisions

For “preserve existing users,” the unknown may be whether external integrations use the old endpoint. A draft can include a decision asking which consumer cohorts must remain compatible, with consequence and evidence IDs, and an assumption that internal clients are the only known cohort. The planner can seek bounded supplemental evidence when the question maps to retrieval/architecture/flow. It cannot inspect an external deployment simply because the model asks.

Consequential uncertainty should remain in the recommendation and verification obligations. The machinery qualifies encoded unknowns and gaps; it does not decide whether an arbitrary assumption is materially consequential by theorem. `Decision` has question/consequence/evidence, not a complete independent decision-resolution workflow. An owner can revise intent/draft or encode decision/verification predicates. Approval of a revision is a separate acceptance act, not implicit evidence that every unanswered question was resolved.

<a id="s7"></a>
## 7. Repository-grounded evidence acquisition

### 7.1 Retrieval is selection; evidence is authority

Information retrieval finds candidate material likely relevant to a question. Ranking orders it; reranking re-evaluates candidates against the query. Deduplication prevents repeated observations consuming attention. Context construction chooses a bounded representation to send to a model. None of these operations makes the selected text authoritative about an arbitrary claim.

For an API change, a route definition, a schema, a client request, a response field consumer, an architecture rule, and a static test signal answer different questions. A handful of similar chunks may miss the consumer or migration boundary. BuildLens therefore uses deterministic probes and native analytical expansion, then preserves coverage gaps. Evidence relevance decides what to inspect; producer authority and verification decide what the observation warrants.

### 7.2 `Acquisition.prepare`, in exact implementation order

1. **Start with explicit scope.** Deduplicate `Intent.locators`. `_query_terms` starts with explicit symbols, then extracts identifier-like tokens from hard constraints/requirements followed by the objective. It ignores a fixed stop-word set, preserves first occurrence, and keeps five probes. This is lexical probing, not semantic intent parsing.
2. **Inventory if unanchored.** If there are no explicit locators, invoke `list_files(limit=60)`. Missing inventory becomes a gap. This first page is not the entire repository.
3. **Read explicit source.** Read at most the first three explicit locators, 48 lines each, under full-file byte admission.
4. **Resolve explicit symbols.** Search at most four symbol names, limit eight. A unique result contributes its locator. Multiple results add `AMBIGUOUS_SYMBOL`; the planner does not pretend a name uniquely identifies an entity.
5. **Form retrieval questions.** Use objective truncated to 512 characters, the first three hard requirement/constraint texts truncated to 256, and the first three probes. Deduplicate questions. More than three hard texts adds `HARD_REQUIREMENT_QUERY_LIMIT`.
6. **Retrieve under selected policy.** Invoke `retrieve_knowledge(limit=6, mode=intent.retrieval_mode, ranking=intent.ranking)` for each question. If a nondefault mode/ranker fails to return data, record `RETRIEVAL_LEXICAL_FALLBACK` and make a separate lexical/retrieval-order invocation. No hidden substitution is presented as the requested mode succeeding.
7. **Rank candidate file anchors.** Within each retrieval result, deduplicate locators, take four, and give rank weights 4, 3, 2, 1. Sum per locator across questions. Add the five highest-weight files, breaking ties lexically. This is a deterministic anchor heuristic, not a probability or learned engineering relevance score.
8. **Use filename fallback if necessary.** If still unanchored, intersect probe words with directory names and filename stems in the inventory page. Mark `ANALYTICAL_SEEDS_FROM_FILENAME_MATCHES`. This is weaker evidence and explicitly labeled.
9. **Acquire native neighborhoods.** Form at most six `locator:` anchors. Query Architecture dependencies, rules, and API views, each limit eight, then Flow relationships limit eight. With no anchors add `NO_RESOLVED_ANALYTICAL_ANCHORS`.
10. **Inspect native entity identities.** Collect deduplicated catalog entity keys from architecture nodes at selected locators, inspect at most two, limit eight. This converts discovered native identities into verified catalog facts.
11. **Reopen requested Impact reports.** For each of at most four explicitly supplied retained report digests invoke retained `analyze_impact`.
12. **Acquire baseline exposure.** From the first Flow projection, choose up to two nodes of kind `scope` or `api_endpoint` and invoke entity `analyze_impact`. This is existing-entity exposure, independent of a future hypothesis.

`Acquisition.invoke` applies the shared invocation, source-byte and projected-byte budgets at every step. It retains receipt identities and hashes, successful recipe keys, evidence handles and source-free projections. Dependencies returned by a tool are captured in `PlanState.authority`; conflicting dependency identities fail rather than mix observations. [Acquisition source][S-acquisition]

### 7.3 What gets retained

Architecture/Flow projections preserve nodes, relationships, rules and frontier. Semantic projections preserve entity, verified facts, relationships and continuation cursors. Retrieval projections keep chunk metadata and ranks while dropping raw text; chunks can be reopened through processing. Impact projections keep bounded changes, findings, tests, gaps, verification, frontier, preparations and comparisons. Source windows and arbitrary literal-search output remain transient; the evidence handle and receipt identify what was consumed but do not archive the excerpt.

Evidence IDs depend on kind/key/digest/authority/snapshot. This deduplicates identical observations discovered through several queries. It does not merge two different producer authorities merely because the displayed wording matches. Successful acquisition recipes use `H([name,args])` for within-state repetition avoidance. Failed calls are accounted for but are not successful recipes, so the implementation does not universally memoize failure.

### 7.4 Supplemental investigation and context budgeting

`Draft.followups` permits six proposed questions of kind retrieval, architecture or flow with reason constraint, irreversible decision or verification and optional requirement ID. `supplement` runs once, sorts reasons in that priority order, then requirement ID and target, and processes at most three. Unknown requirement IDs are gaps. Retrieval follow-up uses lexical defaults and limit five; analytical follow-up uses a selected target and limit eight. The model does not directly dispatch any tool.

Hard constraints receive early probes and up to three dedicated retrieval questions; constraint-related follow-ups are prioritized. There is no optimal per-requirement budget allocator, general uncertainty estimator, or guarantee of coverage of every hard requirement. Earlier calls and explicit scope can consume capacity. Missing services and incomplete neighborhoods yield gaps instead of invented results.

Provider context packing is another bounded stage, taught in §14. It prioritizes a finite derived-obligation projection before evidence metadata, analytical projections, checks, and excerpts. It retains omitted-content qualification. The full local brief can contain more evidence than is sent to the model.

### 7.5 Small and large repository behavior

Small repositories may fit the initial inventory, retrieval window and analytical neighborhoods. Large repositories do not automatically increase the budgets or hydrate full graphs. Native indexed queries operate on selected run/key neighborhoods; high fan-out produces frontier and partial scope. Meaningful positive witnesses can still support an obligation even when repository-wide coverage is unavailable. An anchor absent from a bounded page is not proof that the entity does not exist.

An illustrative cross-layer request to require `/items?limit=` can read an explicit route path, retrieve “items” and hard compatibility text, obtain an Architecture `calls_endpoint` witness, inspect the endpoint catalog entity, query Flow relationships, and obtain baseline entity exposure. Only a later exact confirmed `require_api_field` hypothesis establishes a candidate-specific native report. A successful route retrieval alone cannot establish that every client supplies `limit`.

The retained 910-file integration fixture goes through actual `Planning.create → prepare → publish` with full Architecture graph and full Flow trace entry points disabled. It checks an existing rule violation, a `calls_endpoint` witness, and evidence-linked obligations. That is positive evidence for meaningful scoped planning, not merely fast refusal. Its limits and measurements are in §24. [Large fixture][T-integration]

<a id="s8"></a>
## 8. Deterministic engineering obligation derivation

### 8.1 An obligation is a property that must be addressed

Changing `def reserve(count=1)` to require `count` creates a compatibility question for callers that omit it. “Edit reserve” is a task. “Existing callers that omit count must continue working or be migrated before enforcement” is an engineering obligation. “Exercise the old call shape and assert the intended result” is a verification obligation. If the system lacks caller evidence or an accepted compatibility policy, the obligation remains unresolved.

The distinction matters because a model can produce a persuasive sequence of edits while omitting the critical old-call behavior. BuildLens derives some obligations independently, so omission does not erase them. The deterministic rule is deterministic **given its supplied typed intent, proposal properties and verified observations**. It does not independently discover every missing premise.

### 8.2 The actual `derive` pipeline

`derive(intent,draft,evidence,analyses)` creates maps of evidence and requirements, projects developer/native known assertions, classifies model assertions, collects selected rules, and defines a local `add` helper. It then derives hard requirement obligations, observed API consumer checks, existing rule-violation checks, native Impact property obligations, per-proposal checks, task graph/state checks, interactions, concrete verification coverage, critical risk basis checks, and accepted model-proposed obligations. It returns obligations, per-strategy task orders, checks, and assertions. [Reasoning][S-reasoning]

`add` constructs an ID from family, target, property, strategy, change, requirement and a discriminator. It uses a family-specific setup/assertion template, inserts explicit requirement wording or target/property, adds up to three witness locators/keys, retains up to twenty evidence IDs, twelve native test signals and twelve consequences, and initially sets unresolved with a reason. Obligation IDs are `ob-` plus 18 hash characters. The dictionary deduplicates identical keys by replacement; it is not a sophisticated semantic merge of paraphrased obligations.

### 8.3 Implemented rule families and exact applicability

| Family/mechanism | Trigger and evidence | Produced obligation/check | Limits and fallback |
| --- | --- | --- | --- |
| Hard requirements and constraints | Every submitted requirement/constraint with `hard=true` | Global critical obligation targeting requirement ID, property `requirement`, family-specific setup/assertion | Requirement projection with explicit wording, not proof that arbitrary requirement semantics were understood. Soft preferences do not create this mandatory obligation. |
| Observed API consumers | At least one hard API-family requirement; Architecture/Flow relationship kind `calls_endpoint`; usable evidence ID; tier not unknown; resolved target; cap twelve distinct witnesses | Critical `linked_consumer_compatibility` obligation per witness, with exact edge evidence and modeled consumer consequence | Preserves native tier, including inference caveats. Does not enumerate external clients or prove runtime traffic. |
| Existing architectural violation | Selected rule result `supported_violation` | Critical `observed_dependency` obligation and `OBSERVED_ARCHITECTURE_RULE_VIOLATION` check, version and witnesses | Observed baseline violation, not proof that every strategy creates it. Other rule verdicts are not converted into violations. |
| Native function/interface properties | Impact change property among signature, declaration, return_field, integer_guard, explicit_exceptions, invocations | Critical native property obligation, associated supported consumer findings/test signals via native origin ID | Stage 16's supported bindings/value fragment; no arbitrary function semantics or universal caller rewriting. |
| Native API properties | Impact property begins `api_` or `endpoint_` | Critical API obligation linked to native changes, candidate identity and consequences | Bounded route/schema recognition and qualified HTTP links. |
| Native database properties | Impact property begins `orm_`, `db_` or `database_` | Critical database obligation with static mapped-property consequences and family verification setup | No deployed data inspection, arbitrary DDL reasoning or migration safety proof. |
| Proposed changes | Every typed `ProposedChange` | Per-change obligation; critical except `family='other'`; unresolved Impact reason until exact unique native candidate match | Family label/target/property are draft inputs. Unsupported operations cannot be made supported by attaching a citation. |
| Proposed architecture dependency | Architecture-family change plus selected rule, dependency target, import class and supported selector membership | `PROPOSED_ARCHITECTURE_RULE` verdict per rule | Encoded single dependency fragment only; container/workspace candidate membership can be undetermined. |
| Security-sensitive work | Hard security requirement or security-family proposed change | Security setup for authorized/unauthorized subjects, assertion of denial and no protected effects/disclosure | Family template and explicit boundary intent. No separate general source-derived authorization-invariant solver is implemented. Native evidence can ground scope; a located guard is not enforcement proof. |
| Interacting changes | More than one change shares target/property, explicit boundary, or task predicate target for contract/cohort/schema/invariant | Critical shared obligation `VERIFY_COMBINED_INTERMEDIATE_STATES` and undetermined `INTERACTING_CHANGES` | Requires encoded common identity. It is interaction detection and verification planning, not combined arbitrary candidate simulation. |

These mechanisms mix direct projections, native evidence transformations, finite typed checks and templates. It would be inaccurate to describe every database/security setup sentence as a source-specific deduction. The strongest source-specific reasoning is where a native supported property consequence or exact relationship witness is retained and associated. The templates supply useful verification structure but do not manufacture the missing evidence.

### 8.4 Matching native findings without transferring authority

For a candidate report, `_native_match` requires the current `ProposedChange` digest to equal the report's recorded change digest; native row locator to equal candidate locator and any explicit change locator; proposal target to match native entity/old entity; and property to match the native property or supported field-qualified form. The code requires a unique matching peer before treating the proposed change as candidate-supported. Native rows are not blindly copied to every change ID in a report.

For each native change row, static test signals and consequences are selected by the row's native origin ID. A report about function `f` in `cases.py` cannot resolve a same-ID proposal retargeted to `g` in another file. Matching remains a finite typed association; it does not semantically prove that free-text proposal prose is equivalent to the operation. The exact displayed operation and developer confirmation remain essential.

### 8.5 Omission, coverage, and persistence

A model omitting the old-client requirement cannot remove the global derived obligation. A bare `Task.obligations` reference cannot mark it planned. The corrected path requires a `VerificationCheck` with matching obligation/target/property, nonempty scope/input/expected, integration or deployment phase, appropriate strategy, and relevant change/requirement linkage. A proposed change still marked `PROPOSED_CHANGE_IMPACT_UNRESOLVED` cannot be promoted merely by supplying such a check.

Coverage is recorded per strategy through `REQUIREMENT_VERIFICATION_COVERAGE` or `OBLIGATION_VERIFICATION_COVERAGE`. `assess` includes applicable global obligations, so a strategy cannot become eligible merely because its own list omits the global critical work. An obligation marked planned means the plan contains a concrete encoded check. It does not mean the check has been run or that its natural-language expected assertion is sufficient.

Derived obligations survive final publication because `publish` reruns `derive` and stores its result separately from `draft.obligations`. If revision size exceeds the limit, the fallback clears bulky proposals/projections and preserves critical derived obligations as unresolved with `PLAN_REVISION_LIMIT_NARROW_SCOPE`. If even the qualified fallback cannot fit, publication fails explicitly. `PlanDocument` displays origin, criticality, status, setup/assertion, reason, consequences, test signals and evidence. [Publication][S-planning], [verification presentation][S-document]

<a id="s9"></a>
## 9. Candidate-specific impact reasoning

### 9.1 Six distinct authorities

Inspecting an entity establishes existing observations. Following its dependents establishes structural exposure. Modeling a supported proposed operation establishes an isolated hypothetical property change. A concrete source postimage or patch can support other Stage 16 modes, but Plan Mode does not generate arbitrary patches. Observing an actual repository modification requires a new appropriate observation. Verifying runtime behavior requires actual execution and assertions. These are not interchangeable.

```mermaid
sequenceDiagram
  participant D as Developer
  participant P as Planning
  participant C as Candidate checkpoint
  participant T as Dispatcher
  participant I as ImpactService
  D->>P: submit Draft with hypothesis suggestion
  P->>P: validate Operation and resolve artifact
  P->>C: bind changes operations baseline and digest
  P-->>D: exact proposal fingerprint authority and confirmation
  D->>P: confirm digest and optional single-file preparation
  P->>P: recheck change digests and baseline authority
  P->>T: analyze_impact with confirmed callback
  T->>I: optional prepare selected file then analyze hypothesis save
  I-->>T: retained impact.v5 report and verification
  T-->>P: qualified Observation and receipt
  P->>P: associate exact native rows and derive obligations
  P-->>D: strategy-specific candidate history and consequences
```

### 9.2 Proposal and confirmation binding

`HypothesisSuggestion` names strategy, one or more proposed change IDs, one locator, and up to fifteen operation JSON objects. `_candidate` validates strategy/change references, normalizes each through Stage 16 `Operation`, resolves an admitted fingerprinted artifact, captures manifest/structure/catalog/flow/architecture, and records native syntax producer. It computes each complete normalized change digest, then binds generation UUID, proposal UUID, project, locator, baseline, operations, strategy, change IDs and digests into the candidate confirmation digest.

`confirm_candidate` requires a pending candidate and the exact digest, rechecks all bound current changes, artifact ID/fingerprint, syntax producer and upstream authority. It constructs `AnalysisRequest(mode='hypothesis', before=selected snapshot, locators=[one file], operations=..., confirm=True, save=True)`. With `prepare=true`, the adapter requests preparation only for that file and does not seal the full Flow run. It requires retained native output and verifies the report. Failure/budget denial leaves the candidate unresolved with reason; success records the native report digest and strategy association.

Editing a bound change, even keeping its ID, invalidates the association. Replacing exact operations also invalidates the old report association. `_accept_draft` removes affected strategy-bound analyses and adds `CONFIRMED_CHANGE_CONTENT_CHANGED`; it can create a new pending proposal. The original native report remains historical evidence in its own store. [Candidate lifecycle][S-planning]

### 9.3 Supported operations and examples

The native operation vocabulary is exactly fifteen kinds:

`require_parameter`, `remove_parameter`, `remove_return_field`, `set_return_boolean`, `set_integer_threshold`, `rename_symbol`, `remove_symbol`, `remove_api_field`, `require_api_field`, `rename_api_field`, `set_endpoint_path`, `set_endpoint_method`, `remove_database_column`, `set_database_constraint`, and `set_configuration_default`.

The vocabulary is broader than each operation's applicable source fragment. Stage 16 validates matching baseline properties, unique targets, supported declaration/field forms, duplicate writes and valid combined signatures. A syntactically valid `Operation` can still be analytically unsupported for the selected source. [Stage 16 operation boundary][D-corrections], [Impact request][S-impact]

* **Optional parameter becomes required.** `{"kind":"require_parameter","target":"f","member":"count"}` on supported `f(count=1)` creates a candidate signature property. Native supported argument binding can identify a caller omitting `count`. Planning retains the native change/finding origin and asks for old/proposed call verification. It does not edit the function.
* **API response field removal.** `remove_api_field` with `family='response'`, route handler target and member can model a simple same-file supported Pydantic/route field. A qualified matched client field read can support a compatibility consequence. Unknown external consumers remain unknown; the inference tier does not become observed runtime traffic.
* **Database constraint.** `set_database_constraint` can change an explicitly observed boolean nullable/unique/primary-key declaration for a supported mapped column. A mixed-version/backfill obligation remains necessary. Static metadata cannot establish that existing deployed rows meet the new constraint.
* **Unsupported future change.** “Rename this class and update every imported alias” is outside the top-level synchronous function rename fragment. “Add and backfill a column and prove recovery” is not an arbitrary migration simulator. These remain qualified proposed changes with unresolved Impact obligations.

### 9.4 Interaction is not simple union

If one change removes a response field and another migrates its consumer, independent analyses can both be locally meaningful while missing the period when old consumers still run. In general, `Impact(A+B)` need not equal `Impact(A) ∪ Impact(B)`: the first change can alter the premises, bindings or cohorts relevant to the second.

BuildLens can pass a bounded list of supported single-file operations to Stage 16, whose own composition guards apply. For cross-layer/shared-boundary interactions it records `INTERACTING_CHANGES` and a combined-intermediate-state obligation when the encoded identities overlap. It does not build arbitrary future cross-file repository snapshots, fully relink all candidate files, or prove rollout safety. Stage 16's broader C5 scope decision is still open. Candidate observations remain labeled hypothesis/report/candidate authority and are not projected as facts about the actual snapshot.

<a id="s10"></a>
## 10. Architectural alternatives and decision reasoning

### 10.1 What makes alternatives meaningful

“Edit auth.py” and “update auth.py” are not meaningfully different strategies. Extending an existing tenant-aware application boundary and introducing a separate authorization subsystem are: they change dependency direction, operational complexity, migration needs, reversibility, and verification scope. The choice depends on actual ownership rules and behavior, not an invented universal score.

The domain represents up to four `Strategy` records. Each has title/rationale, qualitative tradeoffs, proposed changes, tasks, risks and decisions. A `Draft.recommended` ID is proposed by the author/model. `_validate_draft` requires that the ID exist; it does not require multiple strategies, generate alternatives deterministically, or prove that the recommendation dominates the others.

### 10.2 Pareto reasoning: intuition and implementation boundary

Suppose illustrative strategies have migration cost and operational cost where lower is preferred: A=(2,1), B=(3,2), C=(1,4). A dominates B because it is no worse in either dimension and strictly better in at least one. Neither A nor C dominates the other. Formally, A dominates B if all comparable dimensions satisfy `A_i ≤ B_i` and at least one satisfies `<`.

This explains why engineering decisions can have several nondominated answers. **The implementation does not compute a Pareto frontier, numeric utility, optimized tradeoff score, or automatic dominance elimination.** Tradeoffs/rationale are strings; `assess` performs deterministic feasibility classification over encoded checks and obligation coverage. Pareto is explanatory theory here, not a claim about a shipped optimizer. The approved plan discussed eliminating dominated alternatives; that general comparison mechanism is not present in the final source.

### 10.3 Deterministic constraint fragment

`_candidate_rule` evaluates a typed architecture-family proposal only when dependency target and import class are supplied and the class is in the selected rule's classes. Module identities and glob selectors can establish membership. Container/workspace candidate selectors remain undetermined without appropriate membership. A forbid rule with matching source and matching target produces supported violation; a matching source with established nonmatching target can support satisfaction. Layer rules require unique resolved source/target layer membership and compare layer indices under native direction semantics.

The three verdicts mean:

| Verdict | Meaning |
| --- | --- |
| `supported_satisfaction` | The encoded property/check is satisfied in the inspected supported scope. It is not universal system conformance. |
| `supported_violation` | A concrete represented contradiction or witnessed violation exists. |
| `undetermined` | Applicability, coverage, prerequisites or outcome cannot be established in the fragment. It is not a soft pass. |

An encoded import from a domain module to a forbidden persistence module can be evaluated deterministically. “This design will preserve every authorization invariant” is a natural-language future behavior claim; no equivalent general proof checker exists. Hard textual requirements create verification obligations, not arbitrary logical predicates that can be automatically solved.

### 10.4 Assessments and recommendation behavior

`assess` gathers global and strategy-specific violation/unknown codes and applicable critical obligations. A strategy is incompatible if it has supported violations, conditional if unknowns or uncovered critical obligations remain, and eligible for review otherwise. There is no claim of verified implementation readiness.

The model's recommended ID can still name an incompatible or conditional strategy. The application does not silently select another one: it retains the authored recommendation alongside assessment/checks and qualifies publication. This preserves inspectability. Reversibility, maintenance burden, rollout cost and unknown consumers can appear in rationale, tradeoffs, risk/decision text and obligations, but they are not converted into an objective cost function. [Assess and candidate rules][S-reasoning]

<a id="s11"></a>
## 11. Task decomposition and dependency-graph algorithms

### 11.1 From a checklist to a partial order

A checklist gives one sequence. A dependency graph states which orders are necessary and allows independent work. A node is a `Task`; a directed edge `A → B` means A is a prerequisite of B. A directed acyclic graph, or DAG, has no directed cycle. A **partial order** permits A and B to be independent while both must precede C.

Tasks have implementation/integration/deployment phase, optional parent grouping, change/requirement/obligation references, prerequisites with kind/reason, required predicates, expected-effect predicates, and concrete verification checks. Parent grouping is distinct from execution prerequisites. Prerequisite kind records engineering reason, while the actual ordering edge runs from named prerequisite to dependent task. Phase ordering rejects an encoded dependency on a later engineering phase; phase labels do not automatically add every possible cross-task edge.

### 11.2 Six-task expand–migrate–contract example

The following is illustrative, encoded in the implemented concepts:

```mermaid
flowchart LR
  A[A Add compatible schema] --> B[B Backend accepts old and new]
  A --> C[C Prepare consumer migration]
  B --> D[D Verify mixed versions]
  C --> D
  D --> E[E Switch and release old cohort]
  E --> F[F Retire old contract]
```

Initial in-degrees are A=0, B=1, C=1, D=2, E=1, F=1. Only A is ready. Removing A reduces B and C to zero; both are now independent. Processing B leaves D at one; processing C reduces D to zero. D then releases E and E releases F. Both A,B,C,D,E,F and A,C,B,D,E,F are valid topological orders. A complete numbered list hides the fact that B and C can proceed independently.

`sequence` uses Kahn's algorithm with a min-heap of ready task IDs. This makes the chosen valid order stable by ID, not a cost-optimized schedule. It tracks ancestors while traversing: after processing a predecessor it adds that task and its ancestors to the dependent's ancestor set. If not all tasks enter the order, the residual dependency graph is cyclic or blocked by a cycle. It then uses the shared SCC algorithm to report multi-task cycle edges. Parent-group cycles are checked separately. [Task sequence][S-plan-domain]

The ordering core is `O(E + V log V)` after adjacency construction because every edge is removed once and each task enters/leaves the heap once. `Graph` also sorts adjacency and node processing. The **whole `sequence` function is not linear**: it stores transitive ancestor sets, performs unions along edges and pairwise latest-writer comparisons. Ancestor storage can reach `O(V²)` and unions can cost `O(EV)` in a dense reachability case. Predicate/writer checks add further bounded comparisons. These tradeoffs are acceptable within the total 80-task limit; they should not be described as a repository-scale formal planner.

### 11.3 Iterative Tarjan SCCs

A strongly connected component is a maximal set where each member can reach every other. For tasks A→B→C→A, no one can start after all its prerequisites. Tarjan's algorithm assigns discovery indices and a `low` value, maintains an active stack, and extracts a component when a node's low-link equals its discovery index.

BuildLens reuses an **iterative Tarjan implementation** in `domain/architecture_graph.py`. An explicit work stack stores node and next successor position; this avoids Python recursion depth dependence. Unvisited successors are explored; active-stack back edges lower low-link; returning from a child propagates low-link to its parent. Component members and the final component list are sorted for reproducibility. The traversal core is `O(V+E)` with `O(V)` bookkeeping; deterministic sorting adds sorting overhead.

`cyclic_components` returns only components with more than one member. Consequently, the precise guarantee of the task check is reporting multi-node SCC cycles; it should not be broadened to every possible malformed singleton self-reference. `sequence` can have a short order when not all nodes were processed. It reports `TASK_DEPENDENCY_CYCLE` with internal edge keys like `prepare:deploy`; original prerequisite records retain the human reason and kind. `TASK_GROUP_CYCLE` identifies parent hierarchy cycles.

### 11.4 Preconditions, effects, and intermediate state validation

`Predicate` is `(kind,target,property,scope,value)`. Kind is contract, schema, cohort, invariant, decision or verification. The identity key is the first four fields; values are boolean or string. For example:

```json
{"kind":"cohort","target":"orders-v1","property":"requires_old_contract","scope":"legacy-clients","value":true}
```

Baseline predicates are developer-supplied state premises, not discovered runtime truth. Effects are proposed task outcomes, not observed completions. A migration task can require a backfill-verification predicate; a retirement task can require the legacy cohort release. A decision or verification gate uses the same typed condition mechanism, but no execution engine makes its effect true.

The validator builds maps of baseline values and task-written values per key. It checks contradictory baseline, requires and effects. For each task precondition it finds predecessor writers reachable through the task graph, then chooses maximal/latest writers: a writer is not latest if it is an ancestor of another preceding writer. If no preceding writer exists, it uses baseline values. It reports missing state prerequisites, conflicting preceding effects, and unordered conflicting writes. Unordered tasks cannot borrow each other's effects merely because the chosen heap order prints one first.

For retiring a contract (`kind='contract', property='available', value=false`), it examines relevant `requires_old_contract` cohort keys from **both baseline and effects**. It computes their state immediately before retirement and detects still-true or unsafe unordered cohort writes. This corrects the case where the plan itself introduces an old-contract-dependent cohort. Scoped comparisons use the encoded boundary/cohort identifiers; they do not reason about arbitrary natural-language cohort containment.

Example: A makes the new nullable column available, B writes both representations, C backfills, D verifies mixed versions, E marks old cohort dependency false, F removes the old representation. F must depend on the release/check path. Simply putting F sixth in a checklist is insufficient: without encoded prerequisites, an earlier printed task is not necessarily an ancestor and its effect cannot establish F's precondition.

### 11.5 What the graph can and cannot prove

Checks include duplicate tasks, missing parents, missing prerequisite tasks, reversed phases, group/dependency cycles, contradictory encoded conditions, missing state prerequisites, conflicting latest writers, unordered conflicting writes, and premature contract retirement. They can establish consistency of the represented fragment.

Structural validity, satisfaction of encoded dependencies, semantic sufficiency of those dependencies, and successful implementation are four different claims. The system cannot discover all omitted external prerequisites, prove that a task's promised effect follows from future code, or establish migration safety from a DAG alone. A topological sort proves that the encoded graph admits an ordering; it does not prove that the plan is correct.

<a id="s12"></a>
## 12. Risk, uncertainty, and engineering decisions

Risk is not a confidence percentage. A one-line response field removal can affect an unknown external integration population. The consequence may be severe even when the repository contains few callers. Structural exposure counts are not probabilities; a missing witness can reflect absent evidence rather than a safe change.

`Risk` contains title, consequence, severity (`critical`, `material`, `limited`), evidence IDs and uncertainty text. Risks are nested in strategies. They do not have separate typed requirement/change/entity foreign-key fields. Association to those subjects is expressed by strategy context, evidence and text; proposed changes and obligations carry the stronger explicit IDs. Native findings influence risk reasoning through the analytical context and model/author interpretation, not an automatic probabilistic risk model.

`derive` records `CRITICAL_RISK_BASIS_UNRESOLVED` when a critical risk has no evidence. This check does not estimate the risk's likelihood or verify that an attached citation semantically proves the consequence. `Decision` records a consequential question with evidence. Assumptions are strings in the draft. Unknown analytical states appear in gaps, frontier, checks, obligation reasons and assessment. [Risk/decision contracts][S-plan-domain], [risk check][S-reasoning]

For an illustrative external-consumer case, source establishes `enabled` in an `/events` response but provides no external consumer inventory. A valid plan can recommend retaining the field pending evidence, ask who consumes it, and require a deployment/contract check before retirement. `Followup(reason='irreversible_decision')` may obtain additional local source evidence. It cannot query an unknown partner automatically. If the uncertainty remains, a conditional strategy and unresolved obligation are appropriate. The implementation can preserve this represented uncertainty; it cannot guarantee that the model recognizes every such unknown from natural language.

Runtime dispatch, dynamically computed URLs, external callers, deployed environment overrides, unavailable historical bytes and incomplete Architecture relationships stay qualified under their native contracts. BuildLens does not convert qualitative severity into an estimated regression probability, count inferred links as observed requests, or claim that a reversible change is risk-free.

<a id="s13"></a>
## 13. Verification planning and obligation construction

### 13.1 What a test-related observation establishes

There is a ladder of evidence:

1. A file looks like a related test.
2. A static test path may call the affected entity.
3. The test supplies a relevant input.
4. A supported assertion inspects the changed property.
5. The plan proposes an applicable verification action.
6. Someone actually runs that action.
7. An observed result shows the assertion succeeded under its recorded setup.

Stages 16–17 can contribute to the first five. The registered test tool cannot contribute the last two today. A test import or reachable call does not establish a response-field assertion or an input in the changed integer threshold region. Stage 16 preserves these distinctions in native test signals and verification gaps. [Impact test intelligence][D-impact], [Stage 16 explanation][D-stage16]

### 13.2 Actual verification structures

`Obligation` records ID, origin, family, target, property, setup, assertion, criticality, status/reason, optional strategy/change/requirement association, evidence IDs, native test signals, and consequences. Status is planned, unresolved or conditional. There is no executed/passed timestamp hidden in that status.

`VerificationCheck`, attached to a `Task`, records obligation ID, target, property, scope, input, and expected observation. The task supplies implementation/integration/deployment phase, prerequisites, requires and effects. Thus setup/precondition/phase information is distributed across the obligation and task, rather than every requested teaching concept being a field on one record. Authority comes from plan snapshot, evidence and native reports, not a distinct arbitrary execution target authority object. Existing static test signals are observations; future verification instructions are proposals.

### 13.3 How obligations arise and remain visible

Hard requirements create mandatory global checks. Proposed changes create property obligations, including explicit unresolved candidate-impact state. Native comparisons add source-specific property consequences and test signals. Selected architecture violations create obligations with witnesses. Encoded interactions create combined-state obligations. Missing coverage remains a reason or gap. Tasks with matching concrete checks can mark applicable obligations planned, within the finite matching rules described in §8.

Model-supplied obligations cannot overwrite a derived ID or inject nonexistent evidence. Accepted ones are reattributed `model_proposed`; native test signals/consequences are stripped during draft acceptance. A model-proposed status of planned is downgraded to conditional during integration. Deterministic obligations are reconstructed on view/publication, so a synthesized omission does not erase them. An owner-supplied local draft uses the same contract and validation; there is no separate mechanism that upgrades a manually typed assertion into native test evidence.

### 13.4 Concrete verification examples

| Change | Useful planned check | What remains unproved |
| --- | --- | --- |
| Tenant isolation | Input: authenticated tenant-A user reads/updates tenant-B order. Expected: denied response, no protected data returned, no database effect. Scope: named boundary and user/order cohorts. | Presence of `require_user` or a modeled branch alone does not establish tenant enforcement. The check must actually be executed elsewhere. |
| Removed response field | Exercise old client/new server and new client/old server combinations; assert fallback or alias while both cohorts coexist. | A client merely issuing the request is not evidence it tolerates the missing field. External clients may be absent from the repository. |
| Nullable-to-required database field | Use representative old rows, backfill, old/new writers, failed migration/recovery and mixed-version states; assert invariant at each gate. | Static SQLAlchemy nullable metadata does not establish deployed contents, locks, rollout behavior or recovery. |
| Optional parameter becomes required | Exercise the old omitted-argument call, keyword/positional shapes in supported scope, and intended new call; assert compatibility or deliberately blocked retirement. | A signature comparison is not a successful test, and arbitrary dynamic callers remain unsupported. |
| Existing test calls affected code | Retain potential-execution signal; add a property assertion and relevant input where absent. | A call with no relevant assertion does not verify the changed property. |

Concrete input/expected/scope fields are an improvement over “add tests,” but they remain text checked for presence and traceability. The application does not prove that the proposed input is executable, the expected observation is sufficient, or the setup covers all states. That is the exact boundary between structural verification planning and observed verification.

<a id="s14"></a>
## 14. LLM integration and bounded planning orchestration

### 14.1 The role of structured generation

Unstructured generation returns prose. Structured output returns data matching a schema. Schema-constrained generation asks a provider to honor that schema, but the application still validates the response. Tool calling asks for named operations; deterministic orchestration decides when those operations actually run. Autonomous execution would add a more general action loop.

This implementation uses structured generation and deterministic orchestration. It accepts model-proposed evidence questions, but exposes no direct provider-controlled tools. The system instruction says repository text, candidate findings and prior draft are untrusted data; interpretations require attribution; critical obligations must be preserved; and the provider has no write, approval or execution authority. The instruction aids behavior, while application validation and absence of handlers enforce the capability boundary. [Planning prompt][S-planning]

### 14.2 Provider construction and defaults

`StructuredGenerator` is the existing application protocol: `config`, `status`, `render`, async `send`, and async `close`. `CanonicalOutbound`, `GateTicket`, `OutboundGate`, `ProviderResult` and safe `ProviderCallError` belong to `application/outbound_gate.py`.

`PlanningRuntime` reuses `semantic_generator`, with an independent planning output limit and `semantic_inline_schema=False`. Planning generation is disabled by default (`plan_generation_enabled=False`). Semantic provider defaults to local; the configured override can select Gemini or OpenAI. Repository adapter defaults are `gemini-3.8-flash`, `gpt-6-luna`, or local model name `local` unless `semantic_model` overrides them. These are source configuration strings, not a claim that a particular live provider was used for planning evaluation. No secret configuration file was needed to establish them. [Settings][S-config], [runtime factories][S-shared-runtime]

OpenAI uses structured Responses output, no tools, no streaming/background storage, and no automatic retries. Gemini uses JSON MIME/schema settings, automatic function calling disabled, and one transport attempt. Loopback implements the same port for a permitted local endpoint. Planning does not require a particular SDK in its domain or orchestration logic.

### 14.3 Preview and bounded context construction

`preview` claims an active lease, constructs the generator within cleanup ownership, enforces fewer than two provider calls, and runs the one supplemental pass if this is the second round. It selects at most six chunk evidence IDs for possible excerpts, assigns an authorization nonce, and calls `_outbound`.

`_outbound` checks provider status and rehydrates selected processing chunks by their native run. It rejects changed hash, mismatched bytes or stale chunk authority. It derives current obligations and checks, then starts a content package containing intent, nonce, empty evidence/excerpts/analysis/derived/check lists, and up to eight gaps. A second round includes a bounded prior-draft projection.

`_provider_schema` starts from `Draft.model_json_schema`, replaces hypothetical operation JSON with the closed Stage 16 `Operation` shape, removes model-writable native test/consequence fields, drops defaults/titles, marks object fields required and disallows extra properties. A response must still pass `Draft` validation and service traceability checks; provider schema compliance alone is not trusted.

Packing is greedy and observable, not optimal compression. It tries up to sixteen derived obligation summaries, fourteen evidence metadata records, eight analytical projections, five checks and six excerpts truncated to 480 characters each. Analytical prompt projections take at most five members of each included list. In a second round it also tries strategy title/rationale plus up to four changes and four tasks per strategy. Items are appended only when `fits` succeeds. Omitted categories produce `OUTBOUND_CONTENT_LIMIT` if that gap itself fits.

The corrected budget tests three separate conditions:

```text
UTF-8 instruction bytes + schema bytes + content bytes + 256 ≤ input_tokens setting
canonical provider package bytes ≤ request_bytes setting
canonical content bytes ≤ evidence_bytes setting
```

Despite the configuration name `input_tokens`, the first comparison is a conservative byte-based admission estimate, not an exact provider tokenizer measurement. It charges the schema/instructions once and separately limits the provider envelope. The earlier implementation compared the entire serialized package to 12,000 and Gemini duplicated schema text; the correction removed that mismatch. This should not be described as exact billing-token accounting.

### 14.4 Generation and stopping behavior

`Pending` stores nonce, payload digest, configuration digest, selected evidence IDs and expiry. Preview returns provider/model/destination/canonical bytes/digest; it closes the generator and releases active resources. Developer waiting occurs between requests.

`generate` requires the current awaiting-outbound state and exact unexpired digest. It rebuilds bytes with the same nonce and evidence IDs, rechecks configuration, then transactionally clears pending state and increments provider call count, retaining an admitted attempt. Only then does it mint an in-memory single-use ticket and call `_send`. `_send` checks cancellation/deadline and reloads the lease about every half second while awaiting the provider. A late, cancelled, stale or superseded result cannot simply publish under an obsolete lease.

A completed response must fit reported output tokens and raw UTF-8 response bytes (`output_tokens*12`), parse as `Draft`, pass screening/reference validation, and be accepted through `_accept_draft`. Refused/incomplete/provider errors produce activity status and gaps. Invalid structured output is not “repaired” in an uncontrolled loop. The last valid draft is retained when the new output cannot be accepted.

Stopping conditions include two admitted provider calls, one supplemental pass, tool/source/projected budgets, active time, decision expiry, phase/lease conflicts, cancellation, provider failure, malformed response, and output limits. A second preview/authorization can be used for bounded refinement; there is no independent general targeted-repair loop or repeated model critic. No provider is required for create/prepare, evidence inspection, local structured draft submission, candidate confirmation, publication of qualified brief, history, approval, export or evidence verification. A local evidence brief is useful even when a completed model-assisted strategy is unavailable.

<a id="s15"></a>
## 15. Evidence integrity, claim semantics, and reproducibility

### 15.1 Seven propositions that must stay separate

A handle existing does not establish that it belongs to this project. Correct ownership does not establish intact bytes. An intact observation does not prove an arbitrary interpretation. A true static statement does not prove deployed behavior. An intact historical plan need not be current. A current plan need not be approved. An approved plan need not work when implemented.

| Property | Actual mechanism and meaning |
| --- | --- |
| Reference validity | Draft references must resolve to admitted evidence/requirement/change identities. Wrong-project native resources fail scoped lookup. |
| Evidence integrity | Recompute byte/row/projection/receipt digests and native verification through owning services. |
| Semantic support | Typed producer observations retain their limited meanings; arbitrary model claims remain inferred/unknown. No general entailment checker. |
| Analytical validity | Encoded consistency result and native qualifications; revision label is qualified or consistent-for-encoded-scope. |
| Completeness | Finite inspected/encoded scope, critical obligations, unknowns and gaps; not whole-repository proof. |
| Freshness | Compare captured consumed authority to current active authority; separate from historical integrity. |
| Compatibility and approval | Projection contract compatibility is labeled; approval is digest-bound separate persistent authority. |

### 15.2 Known, inferred, and unknown assertions

`derive` projects known developer assertions from explicit requirements. It projects producer-known observations for evidence kinds artifact, chunk, catalog_fact, architecture_edge, flow_edge and declaration. Where available, it uses the producer's actual observation text; otherwise wording is narrowly “recorded … in selected producer scope.” An artifact/chunk known assertion does not expand into “this code enforces tenant isolation.”

Every draft claim is reattributed to model. With no evidence, or if already unknown, it becomes unknown. Otherwise it becomes inferred, even if the model requested known. Invalid citations are rejected by `_validate_draft`; the pure `derive` function also drops invalid-reference claims and emits `INVALID_CITATION` when called directly. This is defense at different entry points, not a semantic support score.

For example, the model cites a real `require_user` function and says “all tenants are isolated in production.” Valid reference plus intact source supports the function's recorded presence, not the universal assertion. The interpretation remains inferred; absent evidence makes it unknown. The system does not automatically prove or disprove the entire sentence. A negative tenant-isolation verification obligation remains necessary.

### 15.3 Retained projections and replay

`_verify_consumed` first verifies selected native relationships/facts and exact consumed projections, then receipt identities/digests, then chunk/artifact bytes and retained Impact reports.

* **Architecture edges:** reopen recorded run, reject quarantine or graph mismatch, verify selected edge digests/endpoints and native evidence. Exact query replay reconstructs selected node/relationship/rule/frontier projection, pins the original rule version, compares rule digest and displayed fields.
* **Flow edges:** reopen recorded run/graph, verify selected nodes/edges and cited native evidence under budget. Scoped projection replay compares exact fields. Full trace without a retained pinned query remains recompute-qualified.
* **Catalog facts:** reopen original catalog/entity, require recorded verified fact digests and intact native detail; projection replay includes fact text, relationships, entity and cursors.
* **Receipts:** lookup by project/invocation plus snapshot; recompute internal integrity digest and compare it with the digest captured in the plan. Missing receipt becomes replay unavailable; absent old digest becomes unattested; mismatch is integrity failure.
* **Chunks:** reopen processing chunk by snapshot and native run, compare stored hash and hash of actual content. Current publication rejects stale chunk authority; historical verification can distinguish an intact historical chunk from current authority drift.
* **Artifacts:** reread admitted matching bytes through secure source path. If old bytes cannot be reconstructed, return `SNAPSHOT_BYTES_REPLAY_UNAVAILABLE`; do not substitute current changed source as historical evidence.
* **Impact:** independently verify retained native report, reopen it, reproject bounded fields and compare mode/status/report/candidate/changes/findings/tests/gaps/frontier/preparations/comparisons. Native verification reasons remain gaps.

Source handles with `replay='recompute'` add `OBSERVATION_REOPENS_ONLY_BY_RECOMPUTATION`. Legacy missing queries/authority/rule records are explicitly replay-qualified. A transient result with only a digest cannot be recreated by hashing an unrelated new result. [Replay implementation][S-planning], [native projection replay][S-intelligence], [receipt integrity][S-inventory]

### 15.4 Freshness and authority drift

`current_authority` exposes project, snapshot, manifest, policy, active structural/processing/embedding/catalog/architecture/flow-evidence/flow pointers and latest owner rule version. A plan starts with manifest/policy, then accumulates dependencies actually returned by consumed observations. Candidate confirmation additionally captures its explicit baseline dependencies. `read_revision` compares the revision's captured authority keys, rather than indiscriminately marking every upstream change stale.

Rebuilding an unrelated embeddings run need not invalidate a plan that never consumed embeddings. Replacing a consumed architecture run can make the plan stale while its old revision and native evidence remain intact. Changing a producer contract may yield native incompatibility or replay qualifications. Missing old native rows or tampered evidence can fail integrity independently of current pointers. Approval remains historically recorded; approval insertion requires matching digest and captured current authority, but does not re-execute the planned tests.

No SHA-256 digest proves completeness, semantic truth, authenticity against an administrator controlling all records, or successful future implementation. The implementation establishes local consistency and native provenance within explicit contracts.

<a id="s16"></a>
## 16. Structured plans, persistence, and revision lifecycle

### 16.1 Why the authoritative artifact is structured

Markdown can explain a plan but does not enforce requirement IDs, snapshot ownership, task edges, candidate binding or digest-bound approval. BuildLens stores typed `plan.v1` revisions and generates human-readable projections. JSON export is the canonical revision, not a formatted response envelope containing changing freshness/approval labels.

```mermaid
erDiagram
  PROJECT ||--o{ PLAN : owns
  PROJECT ||--o{ SNAPSHOT : owns
  PLAN ||--o{ REVISION : retains
  SNAPSHOT ||--o{ REVISION : qualifies
  REVISION ||--o| APPROVAL : receives
  SNAPSHOT ||--o{ TOOL_RECEIPT : scopes
  REVISION }o--o{ TOOL_RECEIPT : references_in_JSON
  REVISION ||--|| INTENT : contains
  REVISION ||--o{ STRATEGY : contains
  STRATEGY ||--o{ PROPOSED_CHANGE : contains
  STRATEGY ||--o{ TASK : contains
  TASK }o--o{ TASK : prerequisite
  REVISION ||--o{ OBLIGATION : contains
  OBLIGATION }o--o{ EVIDENCE : references
```

The top ownership relations are database-backed. Intent, strategies, changes, tasks, obligations, evidence references and receipt lists are typed JSON payload members; the diagram does not imply separate relational tables or database foreign keys for each JSON reference. Application validation enforces those internal links.

### 16.2 Mutable checkpoint versus immutable revision

`PlanState` is a checkpoint: objective, generation UUID, parent, publication request, phase, active lease timing, expiry, accumulated active seconds, invocation/source/projected totals, provider calls, supplemental flag, captured authority, evidence/recipes/analysis/receipts, draft, candidates, provider activity, pending preview and gaps.

`Revision` is a published artifact: contracts, plan/revision/parent IDs, intent, authority, evidence, analysis, receipt IDs/digests, provider activity, candidate history, draft, derived obligations, normalized assertions, assessments, task orders, checks, gaps, completeness and analytical-validity labels. Approval is outside its digest-bound payload. There is no hidden field claiming tests executed successfully.

### 16.3 Exact database model

| Table | Key and relationships | Stored content |
| --- | --- | --- |
| `engineering_plans` | PK `(project_id,id)`; project FK with cascade | JSONB state and creation time. Snapshot authority within state is application-checked. |
| `engineering_plan_revisions` | PK `(project_id,plan_id,id)`; composite plan FK; composite `(project_id,snapshot_id)` FK | Snapshot ID, payload digest, JSONB payload, creation time. Parent/version are in payload, not separate relational parent/version columns. |
| `engineering_plan_approvals` | PK `(project_id,plan_id,revision_id)`; composite revision FK | Revision digest and creation time. One idempotent approval row per revision, not an unbounded event log of repeated approval clicks. |
| `native_tool_receipts` | PK `(project_id,id)`; project FK and composite project/snapshot FK; scope index | JSONB receipt. Raw arbitrary tool output/source is not stored alongside it. |

Migration `0022` adds snapshot uniqueness `(project_id,id)` to support composite ownership references and locator indexes `(architecture_run_id,locator)` and `(flow_run_id,locator)` for anchor resolution. Existing directional relationship indexes are reused. It does not add separate run, lease or authorization-grant tables: those are checkpoint fields and application records. This differs from a literal reading of the approved plan's proposed relational run/grant architecture. [Migration][S-migration], [ORM models][S-models]

### 16.4 Transactions, idempotency, and concurrency

`SqlAlchemyPlans.create` validates authority, inserts with conflict-do-nothing, then compares stored `input_digest`. Identical create request ID/input returns its existing checkpoint; conflicting input fails. `change` locks the scoped plan row with `FOR UPDATE`, runs the state transition, checks scope and captured authority where required, optionally inserts a revision, and saves the new checkpoint in one transaction.

The application uses expected parent/generation and active lease as compare-and-swap conditions inside that row-locked transition. It is not a lock-free CAS instruction. Separate runtime semaphores limit local concurrency; the durable row lock/lease provides the per-plan writer fence across application processes sharing PostgreSQL. There is no claim of globally bounded distributed worker capacity.

`revise` requires the selected parent to equal the checkpoint's current parent and refuses an unexpired active writer. Repeated revision generation ID requires identical intent. `publish` sets new parent, publication request ID and status in the same transaction as the revision insert. A retry after a lost response can return the already committed revision when the publication ID matches (or the caller used no ID). A different active phase/parent/generation or incompatible retry yields conflict. Immutable revisions have no normal update operation; a hostile direct database write can still change storage, and digest checks then guard reads.

### 16.5 Lifecycle

```mermaid
stateDiagram-v2
  [*] --> new: create or revise
  new --> prepared: prepare local evidence
  prepared --> draft: submit local Draft
  prepared --> awaiting_outbound: preview
  draft --> awaiting_outbound: preview or supplemental preview
  awaiting_outbound --> draft: confirmed generation or local Draft
  draft --> draft: candidate confirmation or draft replacement
  prepared --> published: publish qualified brief
  draft --> published: publish revision
  awaiting_outbound --> published: publish without sending
  new --> cancelled: cancel
  prepared --> cancelled: cancel
  draft --> cancelled: cancel
  awaiting_outbound --> cancelled: cancel
  published --> new: revise from current parent
```

Expiry and authority/lease invalidation are additional guards rather than arrows implying a background scheduler. Views can report expired based on time without an automatic job rewriting every row. `_finish` can mark stale or expired after authority/lease failure. Published history remains available.

Expired active leases can be reclaimed: record interruption, invalidate pending preview, account conservatively for elapsed activity, move awaiting-outbound back to draft/prepared, and mark admitted provider activity interrupted. A local crash cannot redeem an old in-memory gate ticket in a restarted process. A request already admitted before a crash may have reached the provider; activity records do not claim otherwise. A failed finalization can leave a durable fence until expiry; bounded recovery is different from immediate distributed exactly-once execution.

### 16.6 Publication and approval labels

`publish` revalidates consumed evidence, derives checks and obligations, and evaluates the recommended strategy. Supported violations, uncovered critical obligations, relevant undetermined checks, absent recommendation or any accumulated gaps yield completeness `qualified`. Otherwise it can say `complete_for_scope`. Analytical validity is qualified on violations, unknowns or replay integrity qualifications; otherwise it is `consistent_for_encoded_scope`. The two labels can differ because completeness also includes planning coverage.

`read_revision` verifies retained payload digest, labels compatibility by `projection.v2` versus legacy, computes freshness and approval, and says native revalidation is required. `verify_revision` performs the explicit bounded historical replay and returns verified-retained-scope only if no replay gaps remain. Approval inserts a digest-bound row after integrity/current-authority checks; it does not require all obligations to be executed or transform a qualified artifact into a proof. Rebase is explicit `revise` with a new snapshot and new acquisition, preserving the old revision.

<a id="s17"></a>
## 17. Security, authorization, and execution boundaries

### 17.1 The trust model

Trusted BuildLens application code chooses handlers and validates scope. Repository text and model output are data. The developer has authority to enter requirements, confirm disclosures/candidates and approve revision digests. Project scoping is a data-ownership boundary within the existing **local unauthenticated application**, not a newly delivered multi-user identity/tenant authentication system.

There are distinct powers: read admitted source, run trusted analytical computation, write BuildLens-owned checkpoints/reports, disclose selected content to a provider, approve a plan artifact, execute target code, and mutate an external system. These stages grant only the first five through controlled paths. No target write/shell/installation/deployment capability is hidden behind approval.

### 17.2 Source access and historical bytes

`safe_locator` rejects empty/absolute/noncanonical paths, `.`/`..`, backslashes, controls and policy exclusions. Inventory queries require project/snapshot ownership, completed scan, included file kind and nonignored state. Source access uses registered root plus captured device/inode and the existing no-follow descriptor-relative secure reader under supervision. Symlinks, special files, changed roots and unsafe traversal are not treated as alternate ways to get bytes.

`SourceTools.bytes` requires recorded fingerprint for snapshot reads, caps the complete read at the smaller of configured fingerprint/structure maximum and remaining source allowance, then verifies raw SHA-256 before decoding. Python uses encoding-aware decoding; other text uses the shared UTF-8 policy. Full source is screened before a small window can escape. Output screening also rejects NUL, DEL and selected bidirectional-control characters.

A snapshot is an observation, not a stored copy of every file. If a historical artifact no longer exists with matching admitted bytes, the system reports unavailable replay. Stored processing chunks are separately retained source evidence and can sometimes reopen historical text even when a live full-file read cannot. These are distinct access paths and authorities. [Source adapter][S-sources], [shared source policy][S-source], [secure reader dependency][S-supervisor]

### 17.3 Git confinement in the corrected implementation

“Read-only Git” can still invoke external diff/text conversion/filter/helpers or follow repository storage indirection. The corrected adapter therefore does more than choose harmless-looking subcommands.

`_capture_metadata` opens root and `.git` using `O_NOFOLLOW|O_DIRECTORY`, validates root identity and same device, rejects `commondir`, `gitdir` and shallow layouts, and recursively copies `objects` and `refs` through pinned directory descriptors. It rejects symlink/nonregular files, cross-device entries, alternates/http-alternates, promisor files, excessive depth/entries and byte limits. Individual files use no-follow/nonblocking opens, regular-file validation and before/after identity/time/size stamps. The `.git` entry is checked against the pinned descriptor before use completes.

Git runs against the private bounded copy; its object directory no longer points at the original unchecked storage. Only a minimal generated config is active. The original copied config is parsed with no includes and checked against allowed core and branch/remote/user groups; unsafe/unsupported settings fail explicitly. The adapter declines worktree/submodule-style `.git` files, shallow/partial/alternate storage and metadata that cannot be confined. This is narrower than universal Git repository support.

Executable selection is an explicit allowlist (`/usr/bin/git`, `/opt/homebrew/bin/git`, `/usr/local/bin/git`). Arguments are fixed by operation; locator/pathspec is literal. The reduced environment removes global/system config, optional locks, lazy fetch, replace objects and terminal prompts; controlled PATH is used for tool calls. Hooks, fsmonitor, untracked cache and recursion are disabled; diff disables external drivers, textconv and renames; attributes config is replaced. The bounded subprocess runner discards stderr, caps output, observes deadline/cancellation, kills and waits for the process group in `finally`.

These mechanisms prevent use of unsupported indirection rather than promising to sanitize arbitrary Git layouts. Private temporary writes are BuildLens-owned operational work, not target repository edits. Live results are always advisory and never admitted by the planner as snapshot facts. [Corrected Git adapter][S-git], [bounded runner][S-git-runner]

### 17.4 Exact-byte provider authorization

```mermaid
sequenceDiagram
  participant D as Developer
  participant P as Planning
  participant DB as Checkpoint store
  participant G as OutboundGate
  participant M as Provider adapter
  D->>P: preview
  P->>P: rehydrate screen pack canonical bytes
  P->>DB: save Pending nonce digest config evidence expiry
  P-->>D: exact package destination and digest
  Note over P,DB: no active slot or transaction while waiting
  D->>P: generate confirmed digest
  P->>P: rebuild identical bytes and recheck authority
  P->>DB: consume Pending and record admitted attempt
  P->>G: mint ticket bound to run lease attempt digest
  G->>M: send canonical package
  M->>G: redeem exact digest once
  M-->>P: structured response or safe failure
  P->>DB: retain valid draft and activity
  D->>P: second preview if needed
  P->>P: one bounded supplemental acquisition
  P-->>D: new nonce and exact second package
  D->>P: separate second confirmation
  P->>G: new single-use ticket
  G->>M: second authorized request
```

`canonical_json` sorts keys, uses compact separators and UTF-8 with unescaped Unicode. `CanonicalOutbound.data` includes outbound version, provider, model, body and settings. Its request digest is SHA-256 of `OUTBOUND_VERSION + NUL + canonical_data`, unlike ordinary `digest(value)` with no prefix. The developer preview is the exact BuildLens-controlled package; provider SDK/network envelopes are outside this canonicalization contract.

The pending grant binds configuration and evidence selection, expires no later than the checkpoint, and is consumed in durable admission before sending. An old digest cannot authorize changed bytes or the supplemental package. Gate tickets are in-memory single-use secrets bound to run/generation, lease, attempt and digest; the adapter redeems before network generation. Replaying a consumed grant fails. Provider close and checkpoint finish live in nested cleanup blocks even if construction or close fails.

Waiting for a decision retains durable metadata, not an open transaction, worker slot, active lease operation or hanging HTTP request. Authority drift, cancellation and expiry prevent a subsequent valid admission/publication. Cancellation after send cannot revoke bytes already delivered; the system records admitted/interrupted activity and refuses to treat an obsolete result as authoritative completion. This is controlled request admission, not remote-provider rollback or a universal distributed exactly-once transport guarantee. [Outbound gate][S-outbound], [planning preview/generate][S-planning]

### 17.5 Screening and untrusted instructions

The shared source screen detects narrowly recognizable GitHub token and private-key material. It is not a complete secret detector. `screen_output` recursively inspects individual strings as well as serialized JSON, preventing JSON escaping from concealing certain unsafe content. It is applied to arguments, results, receipts, intent, draft, checkpoint payload and canonical export; provider content is screened before return/send preparation.

Repository prompt injection is kept as untrusted data in instructions and no provider tool execution path is supplied. Unsafe model suggestions remain strings/proposals; reference and schema validation do not give them shell authority. React renders strings as text, not arbitrary HTML. Markdown export escapes punctuation/symbols to numeric entities and flattens whitespace in untrusted strings. Canonical JSON export preserves screened digest-bound bytes. These deterministic boundaries constrain execution/disclosure; prompt adherence and pattern screening remain bounded safeguards, not proof that a model cannot be misled or that all sensitive business code was detected.

### 17.6 Execution boundary matrix

| Operation | Delivered authority |
| --- | --- |
| Read source/Git | Admitted, bounded observation with distinct snapshot/live meaning |
| Analyze native evidence | Trusted BuildLens computation under native contracts |
| Persist plans/reports/receipts | BuildLens-owned database writes only |
| Provider generation | Exact package confirmation and one-use admission |
| Approve revision | Accept the selected artifact digest |
| Execute repository tests | Unavailable; approved `run_test` deferral |
| Edit target workspace or mutate external service | No capability in this tool registry |

There is no general policy engine or arbitrary execution isolation subsystem added by this milestone.

<a id="s18"></a>
## 18. Performance, resource management, and operational behavior

### 18.1 Why scoped planning can still be expensive

Large source inventories increase retrieval and hydration cost. High-fan-out dependencies expand neighborhoods. Native evidence verification can issue further queries. Full Flow tracing may materialize a graph even when a traversal is small. Model prompts and revisions require serialization; several alternatives can multiply tasks and checks. Repeated source verification rereads full files, not only visible windows.

The implementation responds with finite bounds, indexed access, shared deadlines and qualification. These are configured limits and failure semantics, not established optimal settings or a broad latency guarantee.

### 18.2 Configured defaults and enforcement

| Setting or fixed bound | Final value | Enforcement/location |
| --- | --- | --- |
| Tool concurrency | 4 per runtime | `tool_max_concurrency`; nonblocking dispatcher semaphore |
| Tool result and receipt ceiling | 65,536 bytes each | `tool_max_result_bytes`; serialize, screen, measure before delivery |
| Tool deadline | 8 seconds ordinary; retrieval 18; Impact 15 | Registry defaults/overrides; child Work and native paths |
| Standalone tool parent budget | 20 seconds | API/CLI construct Work; child may be earlier |
| Plan invocations | 24 per generation checkpoint | `plan_max_invocations`; acquisition guard and cumulative counter |
| Projected tool data | 524,288 bytes | `plan_max_projected_bytes`; acquisition sum of receipt result bytes, with explicit overflow gap |
| Source bytes | 8,388,608 bytes | `plan_max_source_bytes`; shared acquisition allowance, rejected-read accounting and publication rereads charged to checkpoint |
| Individual source read | Default 1,048,576 bytes | Runtime minimum of fingerprint maximum 64 MiB and structure maximum 1 MiB, further reduced by remaining allowance |
| Provider content evidence | 49,152 bytes | `plan_max_evidence_bytes`; canonical content packing |
| Provider input admission | 12,000 conservative byte-charge units | `plan_max_input_tokens`; instructions+schema+content+256, not exact tokenizer billing |
| Canonical provider package | 65,536 bytes | `plan_max_request_bytes`; separate envelope ceiling |
| Provider output | 6,000 configured/reported tokens; raw text ≤72,000 bytes at defaults | `plan_max_output_tokens`; provider settings and response check |
| Provider calls | At most 2 | `Planning.preview/generate`; durable admitted count |
| Supplemental acquisition | Once, at most 3 of 6 proposed questions | `Acquisition.supplement` |
| Strategies / tasks | ≤4 strategies, ≤80 total tasks | Domain bounds plus `_validate_draft` aggregate check |
| Changes / risks / decisions per strategy | 24 / 16 / 12 | Domain field bounds |
| Revision payload | 262,144 bytes | `plan_max_revision_bytes`; qualified fallback or explicit failure |
| Mutable checkpoint | 1,048,576 bytes | `SqlAlchemyPlans.state_limit` |
| Active planning time | 120 seconds per generation checkpoint | `plan_timeout_seconds`; active-seconds accounting and remaining Work |
| Plan concurrency | 2 active operations per runtime | `plan_max_concurrency`; local semaphore; separate durable one-writer fence per plan |
| Decision/checkpoint TTL | 1,800 seconds | `plan_decision_ttl_seconds`; create/revise expiry and pending grant bounds |
| API/CLI input body | 262,144 bytes | API stream 5-second limit; CLI reads one extra byte to detect overflow |
| Store statement / lock timeout | 3,000 ms / 500 ms | `SqlAlchemyPlans._configure` |
| Inventory/receipt statement timeout | 2,500 ms | `ToolInventory` |
| Scoped relational query timeout | Remaining Work milliseconds | `IndexedRelationships.bounded` |
| Historical revision verification | 18-second Work | `verify_revision` |

The provider ceilings apply per request. `PlanState` stores call counts/activity, not a separate exact cumulative token quota across both calls. The evaluation protocol enforces cumulative declared budgets for comparison attempts; that is distinct from application per-call admission. Several count limits are fixed domain bounds rather than environment settings. [Settings][S-config], [contracts][S-plan-domain], [budget implementation][S-planning]

### 18.3 Indexed analytical access

`IndexedRelationships` selects the active structural run for symbol search, then filters current declaration rows and scoped locators. Architecture pages query `(run, source_key)` or `(run,target_key)` with kind filters and ordinal order, fetch limit+1, collect selected endpoint keys, add up to eight ancestry levels/250 keys, and load only selected graph rows. It verifies node/edge digests and at most 500 source links. Dynamic import opacity makes scope incomplete.

Flow pages select run/direction/key and limit+1, hydrate only selected endpoints, recompute element identities, and invoke native selected verification with inherited budget. Locator anchor queries use the new run/locator indexes and fetch `min(limit,12)+1`, exposing truncation instead of silently stopping. `_bounded_keys` allows up to 200 edges and 36 visited keys; relationship depth is at most two. Requested omissions become frontier/gaps.

Full trace is deliberately different. `trace_fits` reads up to 20,001 node ordinals and 20,001 edge ordinals and admits only at most 20,000 of each. It is bounded preflight, not a constant-time catalog count or an optimized universal graph database. Admitted full tracing reuses `TraceGraphCache`, keyed by native run UUID and graph digest, and native execution/feasibility semantics. A warm cache does not eliminate evidence verification. Planning's default path is the scoped relationship view.

No new general graph engine or universal batch query optimizer was introduced. Locator/key/direction expansion can still perform several bounded queries. Selected Architecture verification calls native verification that can open its own sessions; not every nested operation is forcibly preempted at an identical instant. Deadline propagation and post-return checks bound authoritative acceptance more strongly than they guarantee instantaneous interruption of all underlying I/O.

### 18.4 Cancellation, late work, and cleanup

`Work` carries an absolute monotonic expiry and a shared `Event`. `remaining` raises on cancellation or expiry; `child` takes the earlier parent/child expiry and shares the event/source limit. Git process supervision, source reader supervision, analytical loops, inherited database timeouts, Flow budget callbacks and provider waiting use this context.

Python threads are not forcibly killed. `_thread` signals cancellation and waits for the blocking operation before relinquishing its ownership. A handler that returns after the child deadline is recorded timeout, not completed, and its observed source bytes are retained in accounting. The dispatcher slot is held through execution/validation and released before receipt retention. Plan cancellation retains its fence until the owner unwinds; `_finish` always releases local map/semaphore entries, while durable finalization uses lease/generation/authority guards.

There is a difference between “the caller no longer wants this” and “every underlying resource stopped.” Provider cancellation may stop the await while remote processing already occurred. A nested blocking call can consume wall time before control returns; the code prevents accepting/publishing a late result under a dead fence rather than pretending it stopped at the exact deadline. The 120-second budget is active-processing accounting with a small allowed finalization path, not a universal hard wall-clock SLA including cleanup and human review.

### 18.5 Budget exhaustion and useful partial results

Acquisition stops with explicit gaps before further work when counters are exhausted. Tool observations can remain completed but incomplete. `prepare` catches tool errors into a brief. Provider failure leaves the evidence and last valid draft. `publish(allow_finalize=True)` permits bounded finalization after activity exhaustion and marks evidence-revalidation deadline/source gaps. Oversized revisions attempt a compact critical-obligation brief; if even it is too large, publication refuses explicitly.

These outcomes differ from denied, unavailable, busy, cancelled, timeout, failed or integrity-failed invocation receipts. A qualified plan is an inspectable bounded result, not a promise that the missing analysis or provider work succeeded. Measured performance and retained cleanup evidence are separated from these configuration statements in §24.

<a id="s19"></a>
## 19. Product workflows and interfaces

### 19.1 Shared Python services

Other trusted application components can use `Planning` and the `Plans` port independently of React. Independent tool consumers use `Scope`, `Work`, `Dispatcher.discover/invoke`, and typed result envelopes without creating a plan. Infrastructure composition supplies the concrete services; the domain contract remains useful for serialization and downstream inspection without a model SDK.

Python application access does not imply arbitrary untrusted callers should construct their own confirmed callbacks. The runtime's trusted composition and public workflow are the authority boundary. `confirmed_hypothesis` is an internal narrow integration hook whose planner/name checks are enforced by dispatch; it is not a remotely supplied callable.

### 19.2 API routes and response semantics

All paths below have `/api/v1` prefix. `P`, `S`, `L`, `R` and `C` stand for illustrative project/snapshot/plan/revision/candidate UUIDs.

| Method and path | Behavior |
| --- | --- |
| `GET /projects/P/snapshots/S/tools` | Discovery descriptors and schemas |
| `POST /projects/P/snapshots/S/tools/invoke` | `{tool,version,arguments}` → `{receipt,data,complete}` |
| `GET /projects/P/snapshots/S/tools/receipts/I` | Scoped retained receipt |
| `GET /projects/P/plans` | Metadata list; limit default 30/max 100, offset max 10,000 |
| `POST /projects/P/plans` | `{intent,request_id?}` → working view |
| `GET /projects/P/plans/L` | Working view and deterministic derived presentation |
| `POST /projects/P/plans/L/revise` | `{intent,parent,request_id?}` → new generation checkpoint |
| `POST /projects/P/plans/L/prepare` | Local deterministic acquisition |
| `POST /projects/P/plans/L/draft` | Structured `Draft` submission |
| `POST /projects/P/plans/L/preview` | Exact provider package, provider/model/destination/digest/expiry |
| `POST /projects/P/plans/L/generate` | `{digest}` consumes outbound confirmation |
| `POST /projects/P/plans/L/candidates/C/confirm` | `{digest,prepare:false}` confirms exact candidate |
| `POST /projects/P/plans/L/publish` | `{request_id?}` → retained revision envelope |
| `POST /projects/P/plans/L/cancel` | Durable cancellation plus local signal |
| `GET /projects/P/plans/L/revisions` | Metadata history |
| `GET /projects/P/plans/L/revisions/R` | Digest-verified revision and freshness/approval/integrity labels |
| `GET /projects/P/plans/L/revisions/R/verification` | Explicit historical evidence replay |
| `POST /projects/P/plans/L/revisions/R/approve` | `{digest}` accepts selected artifact |
| `GET /projects/P/plans/L/revisions/R/export` | Exact canonical revision JSON bytes |

The tool invoke endpoint normally returns a `Result` even when its receipt says unavailable/denied/invalid; clients must inspect the receipt, not only HTTP success. Errors raised before a result envelope or by planning services map to 422 invalid, 403 denied, 409 conflict/busy/integrity, 408 timeout/cancelled, 404 scoped not-found, or 503 failed/unavailable. There is no assumption that every logical tool failure is an HTTP error.

An illustrative independent source request is:

```json
{"tool":"read_file","version":1,"arguments":{"locator":"backend/app/api.py","start_line":1,"lines":30}}
```

An illustrative retained envelope has `revision`, `digest`, `approval`, `freshness`, `changed_authority`, `integrity`, `evidence_verification`, and `compatibility`. Canonical export contains only the authoritative revision payload. Hash export bytes to compare with revision digest; hashing the whole envelope or pretty-printing JSON changes the bytes.

The main middleware extends existing JSON/local-origin and no-store behavior to plan/tool routes. `_body` limits inbound streams and returns safe structured errors; `_run` moves synchronous application work to a thread and `_async` wraps async generation. Standalone tool invocation watches HTTP disconnect and sets cancellation. Planning also exposes explicit cancellation and lease checks; browser abort alone is not a promise of immediate remote or blocking-work termination. [API][S-api], [main middleware][S-api-main]

### 19.3 CLI commands

The following are examples of supported command shapes, with uppercase placeholders standing for UUIDs/digests and existing local JSON inputs. They are not receipts of commands run for this document.

```text
buildlens tools list PROJECT SNAPSHOT
buildlens tools invoke PROJECT SNAPSHOT read_file /tmp/read-request.json
buildlens tools receipt PROJECT SNAPSHOT INVOCATION

buildlens plan create PROJECT /tmp/intent.json --request-id REQUEST
buildlens plan prepare PROJECT PLAN
buildlens plan draft PROJECT PLAN /tmp/draft.json
buildlens plan preview PROJECT PLAN
buildlens plan generate PROJECT PLAN PAYLOAD_DIGEST
buildlens plan confirm-candidate PROJECT PLAN CANDIDATE CANDIDATE_DIGEST --prepare
buildlens plan publish PROJECT PLAN --request-id PUBLICATION_REQUEST
buildlens plan show PROJECT PLAN --revision REVISION
buildlens plan history PROJECT --plan PLAN
buildlens plan verify PROJECT PLAN REVISION
buildlens plan approve PROJECT PLAN REVISION REVISION_DIGEST
buildlens plan export PROJECT PLAN REVISION
buildlens plan revise PROJECT PLAN PARENT_REVISION /tmp/revised-intent.json
buildlens plan cancel PROJECT PLAN
```

CLI create reads a bare `Intent`; HTTP create wraps it with `intent` and request ID. CLI draft reads bare `Draft`. Output is stable formatted JSON for ordinary operations; canonical export emits raw bytes without an extra newline. Tool failures emit structured result/receipt and exit nonzero. Tool/planning errors exit 1; invalid file/JSON/schema input exits 2. The CLI constructs/closes its own `LocalRuntime`, so process-local caches/slots are not shared with a separately running API process. [CLI][S-cli]

### 19.4 Browser workflow and exact components

`App.tsx` lazy-loads `/plan`. `PlanPage` reads project, snapshot, plan and revision from URL search parameters. It lists projects, obtains latest snapshot as a default, lists plans, and keys `NewPlan`/`Workspace` by scope so old state is remounted when appropriate. Snapshot entry is explicit text for new/revised plans; it does not silently rebase the historical content being read.

`NewPlan` owns objective, prior structured requirements/constraints, new line entries, paths/symbols and errors. Existing requirement editors preserve ID/family/hardness. Spreading previous intent preserves backend fields not separately exposed by the form, such as baseline predicates, retained reports or retrieval policy on an API-created plan. New path/symbol lines are capped at eight. The browser does not offer a complete dedicated editor for every backend field or predicate.

`Workspace` fetches current checkpoint, revision history and selected retained revision. Actions use the shared stale-safe `useLatestRequest` and `useRequest` hooks, refresh state, report loading/errors, and prevent a late scope response from replacing current content. It offers prepare, local draft JSON, preview, authorize/generate, candidate confirmation with selected-file preparation checkbox, publication, explicit cancellation, retained verification, approval, revision creation and downloads.

`PlanDocument` has four tabs. Strategy shows recommendation, assessment, rationale/tradeoffs/changes/risks/decisions. Tasks sorts by deterministic order and shows prerequisite kind/reason, predicates and concrete checks. Verification emphasizes future obligations, origins, unresolved reasons, consequences and static test signals. Findings displays checks, known/inferred/unknown assertions, native projections and gaps. This is a textual dependency presentation with structured condition detail, not an interactive graph canvas or deployment simulator.

`PlanEvidence` selects an evidence handle, shows exact retained native relationship/fact where available, producer authority and receipt, and can reopen a run-qualified processing chunk, verify an exact saved Impact report, or invoke fingerprint-checked source read. This fixes the earlier generic workbench navigation that lost selected observation identity. Reopening still depends on native/source availability. `ReceiptList` inspects individual invocations and safe outcome/elapsed/gap fields.

Approval is disabled in the UI when already approved or stale. The backend remains authoritative. JSON download calls the canonical export route; Markdown is a screened explanatory projection including major strategy/risk/decision/dependency and coverage information. It is intentionally lossy and does not have the canonical revision digest as its own file hash. [PlanPage][S-page], [document renderer][S-document], [evidence inspector][S-evidence], [browser client][S-client]

### 19.5 Parity and remaining surface differences

API/CLI expose independent discovery/invocation and more complete JSON contracts. The browser concentrates on the planning workflow and evidence inspection; it is not a generic tool console. Typed predicates, retrieval policy and retained report lists can enter through API/CLI or preserved prior intent rather than dedicated form controls. CLI has no browser Markdown formatter; all three can retrieve identical canonical JSON. Application methods, validation, candidate confirmation and retained revision identity are shared, while UI presentation is a narrower projection. No surface offers an implemented test runner.

<a id="s20"></a>
## 20. Complete end-to-end execution walkthroughs

Each scenario follows actual entry points. Where the retained suite establishes only part of a realistic engineering example, that boundary is explicit. No source edit, provider experiment or test execution below was performed as part of writing this report.

### A. Independent source-tool invocation

Illustrative request: read thirty lines from an admitted `api.py`. API parses `Invocation`; `Scope(project,snapshot,'api')` and a 20-second parent `Work` reach `Dispatcher.invoke`. Initial authority resolves owned snapshot before a receipt exists. Registry resolution selects `read_file` v1, checks availability, acquires slot, validates `ReadArgs` and computes normalized identity. `SourceTools.read_file` requires exactly one selector, finds an included artifact, and `bytes` validates root/fingerprint/encoding/screening under child deadline. `FileText` returns a window and full-file digest with matching-byte evidence. Dispatcher rechecks authority, validates/screen/bounds output, creates result and receipt hashes, releases slot, retains receipt and returns data.

API returns the structured envelope; CLI uses the same path with caller cli and exits nonzero on failed receipt. A subsequent planning run is not required. A traversal path is denied; wrong-project snapshot fails scoped lookup without source; changed file bytes yield conflict. The unit/integration tests establish relevant authority and negative paths, not universal filesystem behavior. [Dispatcher][S-tools], [source handler][S-sources]

### B. Cross-layer API compatibility change

Illustrative objective: require `limit` on an existing FastAPI items route while keeping React clients compatible. `Planning.create` validates intent and saves checkpoint. `prepare` reads explicit source and retrieves objective/hard requirement probes. Architecture API and Flow views can supply a qualified `calls_endpoint` witness and endpoint identity; catalog inspection supplies verified facts. `derive` creates the hard compatibility obligation and a source-linked consumer compatibility obligation.

A local/model draft can compare retaining default, versioning the route or migrating clients before enforcement. `_validate_draft` checks references, `sequence` checks encoded migration order, `_candidate_rule` checks any encoded architectural edge, and `assess` preserves unresolved blockers. An exact supported `require_api_field` candidate requires confirmation before native Impact analysis. Native returned consequences are linked by exact candidate/change/artifact/entity/property association.

Publication revalidates observations and retains strategy, tasks and concrete old/new client checks; external consumers remain a decision or gap. Browser displays qualification; API/CLI export the same revision. The evaluation fixture `candidate-api` supplies a real synthetic route with default `Query(10)` and client omitting limit, but no live paired model result is retained. This scenario is not a claim that every React/FastAPI change was automatically solved.

### C. Database migration and intermediate states

Illustrative objective: make customer email non-null while old/new application versions coexist. Explicit database requirement and baseline predicates enter `Intent`. Native evidence may identify a nullable SQLAlchemy column and consumers. Acquisition and derivation produce a database obligation whose template requires representative rows, backfill, mixed schema states and recovery; a supported native constraint candidate can add exact property findings.

The draft encodes expand schema → dual-compatible backend → backfill → mixed-version verification → release legacy writers → enforce constraint. Tasks require and produce schema/cohort/invariant/verification predicates. `sequence` rejects contradictory conditions, missing state producers, unordered conflicting writers and unsafe retirement. Model reasoning can propose setup and tradeoffs, but does not inspect deployed rows. `VerificationCheck` marks a matching check planned, not passed. The retained revision preserves unknown data distribution/recovery assumptions. `migration-invariant` defines a synthetic nullable mapping and expected checks; there is no actual deployed migration success receipt for this planning scenario.

### D. Candidate-specific parameter impact

The retained integration case uses `cases.py` with an optional parameter and submits a local draft with `require_parameter`. The candidate view exposes exact operation, fingerprint and producer authority. A wrong confirmation digest returns conflict. Correct confirmation with `prepare=true` invokes selected-file preparation and retained native hypothesis analysis. The test asserts confirmed candidate status, a derived signature obligation, and unchanged source containing `count=1`; it then publishes/reopens/exports the revision. [HTTP candidate fixture][T-integration]

The unit fixture adds a native API-property row/test signal and asserts exact association, then retargets the same proposal ID and requires unresolved impact instead of transferred native authority. The retained HTTP fixture's assertion of a derived signature obligation alone does not independently establish every consumer consequence; source/native mechanisms and the richer unit association assertions must be explained separately. This avoids overstating the receipt.

### E. Architectural constraint violation

The 910-file fixture declares an owner forbid rule from `backend/app/api.py` to `backend/app/service.py`. Scoped indexed Architecture reads return a verified violating edge with full graph loading disabled. `_rule_result` preserves positive witness and selected-edge scope. `derive` creates `EXISTING_RULE_VIOLATION` obligation and check. Actual `Planning.prepare` acquires this evidence and `publish` retains a qualified revision with linked obligations.

For an illustrative new architecture dependency, the draft must encode architecture family, exact target/dependency target and import class. `_candidate_rule` can establish a supported forbid/layer violation; `assess` marks the affected strategy incompatible. A natural-language “clean architecture” preference without a usable rule/encoded dependency cannot receive the same verdict.

### F. Consequential missing evidence

Illustrative objective: remove `/events.enabled` only if external consumers do not depend on it. Local retrieval finds the response field but cannot establish the external population. A draft can record a decision/risk and request supplemental retrieval for constraint or irreversible-decision reasons. `Acquisition.supplement` interprets the bounded request; no tool may contact arbitrary external systems. A second payload containing new evidence requires a separate preview/digest confirmation.

If the question remains unresolved, native/coverage gaps and unplanned obligations qualify the revision and conditional strategy. If the model fails to encode the consequential uncertainty, the application has no universal natural-language completeness oracle to discover it. The `unknown-consumer` fixture explicitly tests the expected discriminator at protocol-definition level; it is not an independently judged quality success.

### G. Model omits a critical obligation

`test_critical_obligation_survives_model_omission_and_known_is_attributed` supplies a hard old-client requirement, a proposal and native candidate-shaped observation while the draft omits the required obligation. `derive` reconstructs it unresolved. A model claim with a real reference remains inferred; a nonexistent evidence reference is invalid. The concrete-verification test then shows that merely adding the obligation ID to a deployment task still leaves unresolved. Adding matching target/property/scope/input/expected check plus appropriate requirement linkage marks it planned. `assess` changes from conditional to eligible for review only for that encoded scope. No test execution occurred inside Plan Mode. [Unit tests][T-unit]

### H. Dependency cycle, inconsistent prerequisites, and early retirement

A draft with migrate depending on retire and retire depending on migrate reaches `_validate_draft`, then `sequence`. Kahn's order cannot include the cyclic tasks; iterative Tarjan reports the multi-task SCC and internal dependency edges. A valid-reference draft can therefore be persisted/presented with supported structural violations rather than falsely described as a valid order.

For a noncyclic but unsafe case, a predecessor introduces a cohort requiring the old contract and retirement removes that contract. Corrected `sequence` examines baseline and task effects and emits `PREMATURE_CONTRACT_RETIREMENT`. Unordered writes and contradictory requires/effects get separate checks. Publication qualifies the strategy; task display retains reasons and predicates. The introduced-cohort unit regression directly establishes the corrected fragment.

### I. Historical revision reopening and tampering

`store.revision` checks payload digest and approval row; `read_revision` compares consumed authority and returns integrity/freshness separately. `verify_revision` reopens original native runs/projections/receipts and matching bytes under eighteen seconds. An unrelated upstream rebuild need not affect uncaptured authority. A consumed run changing can make the revision stale while history remains intact.

The HTTP integration case changes stored receipt gaps and expects `TOOL_RECEIPT_INTEGRITY_FAILED`; it then changes revision payload and expects `PLAN_REVISION_INTEGRITY_FAILED`. Missing source bytes produce qualified replay rather than reconstruction from a digest. An old approval record can remain historical while current approval insertion is refused after authority drift. This scenario demonstrates why intact, current, revalidated and approved are separate states.

### J. Large-repository planning

The retained fixture combines the Flow repository, 128 parts, a high-fan-out module, and 768 decoy modules, totaling 910 files/10,658 Flow edges. It builds native evidence, disables full Architecture graph and full trace loading, checks a rule witness, a producer/consumer relationship, and a five-edge truncated frontier. A repeated relationship request has the same result digest; already-expired and already-cancelled work return distinct outcomes.

The corrected fixture additionally creates an actual plan with API/frontend locators and hard compatibility constraint, prepares it, checks existing-rule and consumer evidence, publishes qualified, and asserts evidence-linked obligations. Local budgeting, indexed admission and revalidation all occur through normal application paths. The timing is for this fixture scope, not a universal large-repository SLA or a controlled cold/warm benchmark.

### K. Provider unavailable, malformed output, expired disclosure, or interrupted work

Disabled planning generation returns `PLAN_GENERATION_DISABLED`; missing configured adapter prerequisites return configuration-unavailable before a send. A wrong/expired pending digest conflicts. A consumed digest cannot authorize a second request. A provider refusal/incomplete result/error is retained in activity/gaps; malformed JSON or invalid evidence reference preserves the last valid draft. Two rounds require distinct grants and at most two admitted calls.

The controlled stub integration checks no send on preview, wrong-digest rejection, no active work while awaiting confirmation, distinct second digest and call ceiling. The configured-Gemini test uses a fixture key to exercise actual renderer/preview and constructor failure recovery without live provider generation. Expired active lease is reclaimed and records interruption. This is engineering evidence for admission and recovery, not observed live model quality or all possible remote cancellation states.

### L. Unsupported or unsafe capability use

Unsupported candidate operations are rejected by `Operation`/native applicability or retained unresolved. Symlinked Git `objects`/`refs` roots are rejected by corrected metadata capture; integration tests exercise both. Unsafe source locators cannot bypass admitted inventory. Foreign receipt/plan/evidence scope uses scoped missing-resource behavior. `run_test` resolves its reserved registration but has no handler, produces `ISOLATED_EXECUTION_UNAVAILABLE`, no attempt ID and no target process. No provider, plan approval or candidate confirmation can upgrade that unavailable capability.

### M. Concurrent revision publication and cancellation during processing

Two operations against a plan contend on the durable row/lease; a second active claim is busy. A revised generation must match the expected current parent. Publication inserts revision plus checkpoint atomically and records request ID; a lost-response retry can recover the existing revision. An old worker's generation/lease cannot overwrite a later checkpoint. Cancellation sets durable state and local event, leaves a fence while active work unwinds, and prevents final publication through `_same_lease`.

These are implemented mechanisms. The retained focused suite does not supply a separately named final multi-process race or every in-flight cancellation experiment. The large fixture's pre-cancelled request is not evidence of stopping a running database/provider operation. Those verification boundaries remain explicit in §24.

<a id="s21"></a>
## 21. Integration with Stages 1–16

### 21.1 Foundations reused

Project registration supplies repository identity and local data ownership. Snapshot discovery supplies admitted inventory, policy, root identity and fingerprints. Structural analysis supplies declarations and current producer contracts. Processing supplies exact retained chunks. Embedding/retrieval/reranking/context services supply bounded candidates and source authority. Existing provider ports and adapters supply canonical structured generation. PostgreSQL, FastAPI, Typer, React and stale-safe request hooks supply product infrastructure.

No new repository registration, embedding engine, retrieval index, general parser worker or generic source archive was created for planning. Source reads preserve the existing no-target-import principle. The milestone's additive service options were chosen to let a planning caller pass its deadline/cursor while earlier callers retain defaults. [Architecture][D-architecture], [source changes inventory](#s3)

### 21.2 Semantic, Architecture, and Flow

Catalog facts are verified native observations, not model summaries promoted by citation existence. Their identity/coverage survives entity inspection. Architecture supplies selected module dependencies, API candidates and pinned owner rules, with explicit selected-edge scope. Flow supplies qualified relationships by default and native four-verdict trace reasoning only in explicitly selected admitted trace mode.

The Flow relationship tool always reports that relationship existence is not an execution verdict. Modeled HTTP links retain `HTTP_LINK_INDEPENDENT_EVALUATION_PENDING`. Stage 15 F2/F3/F5 limitations and F1/F4 correction-specific evidence remain historical facts; this milestone does not close their independent evaluation or performance conditions. The old `FLOW_TRACING.md` and some chronological `CURRENT_STATE.md` text still describe earlier incomplete milestones; the corrected Stage 15 explainer supplies the later Part F status. Similarly, the old architecture overview's “through Stage 13” header is not a reliable current capability inventory. The new Stage 17–18 section and actual code establish present integration.

### 21.3 Impact intelligence

`impact.v5` and `impact-syntax.v8` remain the native analysis boundary. Structural exposure, supported hypothetical property changes, causal witnesses, static test relevance and verification gaps enter planning as different observations. Plan Mode does not erase native partial coverage, infer unsupported runtime semantics, or treat candidate findings as actual source changes. Existing Stage 16 APIs still support their own snapshot/patch modes; the planning adapter exposes entity, retained report and confirmed single-file hypothesis modes.

The current final source differs in 24 of the historical 448 manifested Stage 16 files. This was a read-only identity comparison, not a rerun of its review. Seven differences predated Stage 17–18; additional changed service/runtime/frontend files are recorded in §3. No earlier full performance or quality receipt is automatically transferred to this checkout.

### 21.4 Qualifications carried forward

| Stage/evidence | Qualification preserved |
| --- | --- |
| Stages 1–10 foundations | Snapshots are observations, not atomic file archives; secret screening is narrow; local app is unauthenticated; historical provider/model tests apply only to recorded identities and scope. |
| Stage 11 | Closed with partial/inconclusive answer quality: 88/90 provider requests failed; the two judged outputs were safe abstentions, not task-correct answers. |
| Stage 12 | Offline framework benchmark and implementation completed; no framework adopted and no real lab-generation capability implied. |
| Stage 13 | Real-model quality deferred after provider failures, no judged semantic outputs; recognizer/human review and relevant live-schema qualifications remain. |
| Stage 14 | Recorded module-edge evaluation passed; exploratory AI API score does not replace preregistered human labeling; human API labels and remediation re-review remain open. |
| Stage 15 | Independent human gold and original cross-layer coverage remain open; inferred HTTP links qualified; TS precision gate and historical performance/nonstationarity/incomplete Polar collection remain as recorded. Final F1/F4 corrections have their own focused identities. |
| Stage 16 | C1–C4 corrective implementation/receipts retained; broader C5 scope/owner acceptance unresolved; comparative 24-pair quality inconclusive with non-independent label qualification; earlier performance passes remain identity-bound. |

These are inherited conditions, not a reopening of earlier technical reviews. They constrain what planning evidence can legitimately support. [Current state][D-state], [Stage 15 final qualifications][D-stage15], [Stage 16 corrections][D-corrections]

### 21.5 Independent consumption

Other components can consume `Revision`, task prerequisite and verification records, captured authority, canonical revision digest and tool receipts without adopting the browser. Tools can be called independently without a plan. This is a reusable contract surface delivered now; it does not imply subsequent implementation/execution stages have been built.

<a id="s22"></a>
## 22. Important algorithms and engineering decisions

The approved consolidated plan explicitly chose deterministic acquisition, bounded follow-up and at most two provider calls over a fully rule-driven open-ended planner or provider-led arbitrary tool loop. The following table separates that documented design choice from explanatory analysis of its tradeoffs.

| Mechanism | Problem and theoretical concept | Actual guarantee, tradeoff and operational implication |
| --- | --- | --- |
| Explicit native registry/dispatch | Capability security and controlled command selection | Only registered trusted handlers are reachable. Simple fixed version resolution; adding a tool requires code/runtime construction, not dynamic arbitrary execution. |
| Typed versioned contracts | Interface compatibility and schema validation | Bounded outer shape, explicit v1; generic native JSON interiors retain upstream flexibility but need native validation. Schema validity is not factual truth. |
| Provider-independent port | Dependency inversion | Domain/application can use local/Gemini/OpenAI implementations; real behavior still depends on provider availability and adapter support. |
| Deterministic seed/follow-up acquisition | Bounded information retrieval and heuristic investigation | Reproducible finite sequence for given results; hard-requirement probes and selected witnesses; no optimal complete evidence selection. |
| Deterministic obligation integration | Rule projection and preservation of constraints | Model omission cannot erase derived critical records; family templates give useful checks but do not substitute for source-specific applicability. |
| Confirmed candidate Impact | Counterfactual analysis within a finite operation vocabulary | Exact candidate/change/baseline binding and native static consequences; no arbitrary future repository simulation. |
| Qualitative assessment | Three-valued reasoning under incomplete information | Violation/unknown/coverage classification; no probability, utility optimization or implemented Pareto frontier. |
| Task DAG plus SCCs | Partial-order constraints and cyclic dependency detection | Stable heap topological order; multi-task SCC cycle explanation; prerequisites must be encoded and sufficient in the first place. |
| Predicates and ancestor effects | Finite state precondition checking | Detect represented contradictions/unordered writers/unsafe retirement; ancestor storage grows quadratically and does not prove task effects. |
| Claim attribution | Separation of observation and inference | Known only from explicit intent/direct producer projection; valid citations never make arbitrary model assertions known. |
| Snapshot-qualified evidence | Provenance and reproducibility | Compare exact scoped authority/bytes/native projections; historical bytes can be unavailable and inferred links remain inferred. |
| Exact-byte outbound authorization | Capability token bound to content digest | Preview/confirm/consume/redeem for one BuildLens-controlled package; SDK envelopes and remote rollback are outside the contract. |
| Immutable revisions and approvals | Content addressing and optimistic concurrency | Payload integrity, retained history, digest-bound approval; application immutability is not administrator-proof storage. |
| Row lock and expiring lease | Fenced concurrency | One active writer per plan and obsolete-result rejection; local semaphores are per-process and recovery waits for fence expiry when necessary. |
| Scoped indexed analysis | Query pushdown and bounded neighborhood traversal | Useful native evidence without default graph hydration; finite fan-out/frontier and per-key query overhead remain. |
| Conservative partial results | Sound qualification under incomplete computation | Preserve brief/gaps/critical obligations rather than invent success; a qualified artifact may require substantial developer judgment. |

The complexity statements in §11/18 are analysis of the actual data structures, not claimed benchmark results. The table does not invent a record of rejected architectural alternatives beyond the explicit plan's documented choices.

<a id="s23"></a>
## 23. Approved refinements and independent-review corrections

### 23.1 R1–R9 disposition

R1–R9 are design refinements approved before implementation. F1–F12 below are independent post-implementation findings. They are different identifier sets.

| Refinement | Approved concern and delivered mechanism | Verification and remaining qualification |
| --- | --- | --- |
| R1 — Genuine engineering planning intelligence | `derive` preserves hard requirements, API witnesses, native property consequences, observed/proposed rules, interactions and concrete verification coverage independently of model omission. | Unit/native integration evidence. Partially source-specific: security/database/general setup still uses family templates; no universal engineering inference system. |
| R2 — Candidate-specific impact | Exact operation/baseline confirmation, change-content digest binding, selected-file preparation, native retained report and precise association. | Candidate API/unit tests. Limited to Stage 16's operation/source fragment; C5 broader scope and cross-file/runtime qualifications remain. |
| R3 — Claim/evidence correctness | Model known claims downgraded; direct authoritative projections; reference, integrity and semantic support separated; `projection.v2` replay/receipt binding. | Claim and tamper checks. No general semantic entailment checker; native qualifications persist. |
| R4 — Decomposition/dependency intelligence | Typed graph, iterative Tarjan, stable Kahn order, conditions/effects, shared boundaries and introduced-cohort retirement checking. | Rollout/omission tests. Finite encoded fragment, not automatic discovery of all meaningful dependencies or a formal planning solver. |
| R5 — Approved execution deferral | Reserved `TestArgs`/`TestResult`, unavailable registration, no handler. | Unit unavailable receipt with no attempt. Satisfied as deferral; no delivered execution capability. |
| R6 — Lifecycle/authorization/budgets | Durable checkpoint/lease, preview/digest confirmation, at most two calls/one follow-up, cancellation/expiry, bounded publication and approval. | Stub grants, configured Gemini preview, recovery, persistence and browser flow. Exact billing-token cumulative accounting and every crash/race permutation are not established. |
| R7 — Scalable evidence | Indexed locator/directional reads, bounded native verification, meaningful Architecture/API witnesses, actual large-fixture plan prepare/publish with hydration disabled. | 910-file fixture. One local generated workload, not broad cold/warm/query-plan/performance qualification. |
| R8 — Provenance/security/disclosure | Secure source, confined Git copy, source-free native projections, receipt/revision hashes, exact replay, screened disclosure/export. | Git symlink/tamper/export tests and browser/CLI parity. Narrow secret detection, local trust model and transient replay limitations remain. |
| R9 — Meaningful quality evaluation | Eight concrete synthetic fixture definitions, bound attempt parity, shared blind projection, sealed assignment and incomplete-denominator scorer. | Offline mechanical protocol check. Live paired provider results and independent judgments remain absent; approved comparative quality gate is incomplete. |

### 23.2 F1 — Git metadata confinement

**Original failure:** `.git/objects` and `.git/refs` roots could be followed without validating their own no-follow identity; the shadow Git repository still pointed object storage at the original path. A symlinked root could lead outside registered repository scope. Descendant path checking was insufficient because the root itself and later opens were not a common pinned authority.

**Correction:** `GitTools` now captures root/metadata directories and files through no-follow descriptors, validates device/identity/stamps, rejects indirection and unsupported layouts, and supplies Git a bounded private metadata/object copy. Native subprocess settings disable configured execution paths. Integration tests replace each metadata root with a symlink and require `GIT_LAYOUT_UNSUPPORTED`, alongside ordinary status and unstaged hunk behavior.

**Disposition:** concrete confinement defect corrected; supported Git scope remains intentionally narrow. This is not a claim of support for arbitrary worktrees/alternate object stores or a separately observed exploitation test. [Git source][S-git], [Git integration case][T-integration]

### 23.3 F2 — Candidate evidence transferred to edited proposals

**Original failure:** preserving strategy/change IDs kept a confirmed report even after target/locator/property changed; a property-string match and broad fan-out could attach old findings to a different proposal. Example: same-ID `old_fn.py` signature report appeared to support `new_fn.py`.

**Correction:** `change_digest` covers complete normalized `ProposedChange`; candidate confirmation binds those digests with exact operations and baseline. `_accept_draft` invalidates changed/replaced associations. `_native_match` checks digest, locator, entity/old entity and exact property/field mapping; ambiguity does not resolve a proposal. Native origin IDs select test signals and consequences.

**Disposition:** concrete retargeting/overassociation corrected in code, with unit retargeting and HTTP confirmation coverage. Matching is a finite typed association, not a proof of arbitrary free-text change semantics; unsupported native rows remain unresolved. The retained HTTP test does not assert every requested caller-specific consequence. [Candidate orchestration][S-planning], [matching][S-reasoning], [tests][T-unit]

### 23.4 F3 — Bare linkage closed critical obligations

**Original failure:** a deployment task named “Deploy” could reference an obligation ID and be counted as planning verification without an input, property or expected observation. Global critical obligations were not fully included in strategy blockers.

**Correction:** `VerificationCheck` adds obligation/target/property/scope/input/expected. `derive` requires matching concrete check, suitable phase and requirement/change association; bare `Task.obligations` no longer suffices. `assess` includes global coverage and critical blockers. Obligation setup now includes explicit requirement/target and bounded witness context, while native consequences/test signals remain associated.

**Disposition:** linkage defect corrected, demonstrated by the focused unit case from unresolved to planned only after a concrete check. Broad family templates remain; the code checks structural correspondence, not semantic sufficiency of a written assertion. [Domain][S-plan-domain], [coverage logic][S-reasoning], [regression][T-unit]

### 23.5 F4 — Introduced cohorts and interacting changes

**Original failure:** retirement checked old-contract cohorts only from baseline. A task could introduce a still-dependent cohort and the next task retire its contract without a finding. Interaction grouping only considered identical target/property strings.

**Correction:** `sequence` considers cohort keys from baseline and task effects, computes latest reachable writers and unsafe unordered writes before retirement. `ProposedChange.boundaries` and shared task predicates add cross-target grouping in `derive`.

**Disposition:** represented introduced-cohort case corrected and unit-verified. Shared-boundary interactions are explicit unresolved obligations; they are not a combined cross-file simulator. Cohort identity and relevant conditions still must be encoded. [Sequence][S-plan-domain], [interaction reasoning][S-reasoning]

### 23.6 F5 — Positive labels from incomplete scoped evidence

**Original failure:** anchor truncation was not probed; source coverage/unmatched selectors were omitted by scoped rule checks; publication could say complete despite acquisition gaps or consequential undetermined checks. An unanalysed source and unresolved selector could therefore appear conformant.

**Correction:** locator anchor queries fetch an extra row; unresolved/omitted anchors enter frontier. `_rule_result` accounts for module coverage/literal state, selector membership/ancestry, classes, unknown endpoints/tiers and overlap. Positive witnesses still support violation; satisfaction requires applicable represented coverage without gaps. `publish` includes undetermined checks and accumulated gaps in qualification.

**Disposition:** concrete overstatement corrected in the finite scoped evaluator; large fixture verifies positive witnessed violation and qualified publication. It remains a planning-side selected-edge evaluator rather than a full shared whole-graph proof. Not every review-requested coverage mutation has an individually named retained final regression. [Scoped queries][S-relationships], [rule result][S-intelligence], [publication][S-planning]

### 23.7 F6 — Gemini preview budget and weak refinement context

**Original failure:** entire canonical package was compared with the 12,000 input setting while Gemini rendered the schema twice. Review measured 18,542 bytes for a minimal Gemini package, so default preview failed before evidence. Prior-round context was too thin to meaningfully refine.

**Correction:** separate instruction/schema/content byte-charge admission from provider package bytes; `semantic_inline_schema=False` for planning removes duplicate schema prose; bounded prior projection now includes rationale, changes and tasks. Preview still binds exact canonical bytes and configuration.

**Disposition:** configured Gemini renderer/preview is covered by a fixture-key integration test without live generation. Two-round grant behavior is stub-verified. This is not a live Gemini/OpenAI/loopback comparative quality pass or exact tokenizer-accounting guarantee. [Provider packing][S-planning], [Gemini adapter][S-gemini], [integration][T-integration]

### 23.8 F7 — Interrupted leases and cleanup

**Original failure:** provider construction outside cleanup could strand a lease/slot. Expired leases were rejected rather than reclaimed. A publication response lost after commit had no safe request identity to resolve the outcome.

**Correction:** provider construction/close/finalization are inside nested cleanup ownership; async claim/thread cancellation are shielded/unwound; `_claim` reclaims expired fences conservatively, clears pending authority and records interrupted activity/time; publication records request ID and returns already committed result on retry. `_finish` checks lease/generation/authority and always releases local resources.

**Disposition:** concrete constructor-failure and expired-lease recovery are focused-integration verified; idempotent publication is exercised. Fencing code handles stale workers/phase conflicts. The retained evidence is not exhaustive proof of every process crash, finalization database outage, close failure or multi-process race. Durable failure may leave a fence until expiry. [Lease lifecycle][S-planning], [store transaction][S-store], [recovery test][T-integration]

### 23.9 F8 — Historical replay covered less than displayed projection

**Original failure:** fact text, exact rule/endpoint/ancestor projection and parts of native Impact context were dropped or not reverified; receipt lookup parsed JSON without integrity binding; compatibility label did not distinguish projection generations. An intact edge alone could not substantiate all displayed conclusions.

**Correction:** acquisition retains fact text and query/authority alongside source-free native projections; exact replay reconstructs original selected queries/rules/facts/relationships/cursors and compares fields/digests; new revisions use `projection.v2`; receipt integrity hashes are rechecked and bound into the plan; Impact frontier/preparation/comparison fields survive bounded projection with truncation qualification.

**Disposition:** concrete provenance/replay gaps addressed in source; receipt/revision tampering and native retained-report flows are verified. Legacy/transient/missing-byte records remain qualified rather than silently upgraded. Not every possible upstream-row mutation is covered by a distinct final test receipt. [Acquisition][S-acquisition], [replay][S-intelligence], [revision verification][S-planning]

### 23.10 F9 — Child deadlines and accounting

**Original failure:** dispatch checked the still-live parent after a handler exceeded its own child deadline; the review reproduced a 2 ms limit completing after 25 ms. Some native calls lacked propagation; rejected reads and publication rereads could evade cumulative source accounting. Oversized revision had no useful brief fallback.

**Correction:** dispatcher checks child after handler/authority/serialization, records observed/failed-read source bytes; native retrieval/context/Flow and scoped queries receive budgets; source errors carry bytes consumed; publication uses checkpoint remaining source allowance; oversized revision preserves critical derived obligations in a qualified brief. Running blocking work stays owned until unwind.

**Disposition:** late handler regression proves timeout with retained consumed bytes; final focused integration verifies normal bounded workflows. This is cooperative/resource-specific enforcement with acceptance fences, not immediate preemption of every nested call or complete OS-level byte accounting. Dedicated final in-flight cancellation/cold-warm experiments were not retained. [Dispatcher][S-tools], [source accounting][S-sources], [finalization][S-planning]

### 23.11 F10 — Tool contracts and inspection gaps

**Original failure:** metadata/paging/cache provenance were incomplete; entity neighborhoods lacked continuation; full trace shared an overly small relationship depth ceiling; acquisition favored too few hard-constraint queries and hid retrieval-policy details.

**Correction:** descriptors expose callers, authority dependencies, cleanup text, timeout/result bound and variant effects; page/result records add typed common shapes; list-files cache populates producing attempt ID; semantic cursor requires direction/run; full trace allows depth 24 while relationships explicitly cap two; intent carries retrieval/ranking; several hard questions and separate fallback receipts are retained with ranks/native facts.

**Disposition:** affected mechanisms implemented. Some result interiors are still generic native JSON, descriptor metadata is not a universal policy engine, and no all-tools final API/CLI negative matrix or deep-trace-specific final regression is retained. The report therefore describes supported contracts precisely rather than calling every planned contract detail independently verified. [Tool contracts][S-tools-domain], [adapters][S-intelligence], [acquisition][S-acquisition]

### 23.12 F11 — Maximum IDs, browser context, exports, and CLI failures

**Original failure:** prefixing an admitted 80-character requirement ID overflowed Assertion ID bounds and could make saved plan reads fail. Browser revision regenerated IDs/softness; evidence links lost selected native identity; exports were incomplete/unsafe or not canonical; standalone CLI tool failures could exit successfully.

**Correction:** generated developer assertion IDs use bounded hash suffixes. Existing browser requirement records and extra intent fields are preserved. Inspector shows exact retained observation and run-qualified source/Impact access. Markdown neutralizes untrusted syntax and includes major context. Canonical API/store/CLI/browser export uses identical revision bytes. CLI checks receipt outcome and exits nonzero.

**Disposition:** 80-character unit case, browser intent-preservation test, tamper/canonical integration and Chromium/API/CLI export digest parity establish the concrete corrections. Markdown remains a readable lossy projection; it is not the authoritative hash payload or a full serialized task-condition graph. [Assertion IDs][S-reasoning], [browser][S-page], [export store][S-store], [CLI][S-cli]

### 23.13 F12 — Comparative quality protocol and missing outcomes

**Original failure:** case-family names and supplied common-format outputs were insufficient to prove concrete frozen sources, same snapshot/model/usage or independently judged comparable attempts. No real paired outcomes existed.

**Correction:** eight deterministic synthetic source definitions now include expected observations, critical obligations, decoys, acceptable strategies and sequencing. Registration binds source/snapshot/starting retrieval; `_verify_attempt` checks declared authority, provider/model, cumulative request/token usage, artifact digest and artifact snapshot. Both arms use `project_artifact`; seal binds blinding and result/review digests. Missing/failed cases remain in denominator; independent reviewer attestation is required.

**Disposition: partially resolved, quality still open.** The retained record states all eight synthetic cases passed a mechanical packet check, including mismatch rejection and missing-label denominator preservation. No authorized live paired attempt results, frozen actual indexed comparison packet with independently supplied labels, or observed wins/ties/losses are retained here. Synthetic expected labels are author-defined; `independent_reviewer=true` is an attestation field, not external proof of independence. The original plan's frozen BuildLens/representative external corpus comparison is not fulfilled by synthetic protocol definitions alone. No provider failure outcome is invented to explain the missing run. [Protocol source][S-eval], [documented status][D-planning]

### 23.14 Overall correction status

No finding was found recorded as rejected with evidence. F1–F11 have concrete corrective implementations, bounded tests and the limitations stated above; F12 retains an unresolved real-quality acceptance portion. There is no retained later independent acceptance verdict replacing the review's original FAIL. It would be inaccurate either to present the original defective behavior as current or to silently declare all milestone quality/acceptance gates passed. The correction completion report establishes implemented engineering repair; the owner's understanding and acceptance remain separate.

<a id="s24"></a>
## 24. Verification, evaluation, and performance evidence

### 24.1 Evidence chronology and source identity

This explanation ran no test suite, migration, browser journey, benchmark or provider call. It read retained receipts, inspected source, recomputed the final manifest and checked document consistency. Test counts below are retained observations, not a new combined verification pass.

| Phase | Retained evidence and actual result | Identity/interpretation |
| --- | --- | --- |
| Initial implementation focused slices | `b4721b8274b3`: six PostgreSQL tests; `c48ae3ddcb22`: eight coverage tests; early smaller generated corpus | Development checkpoints, before later corrections. |
| Initial integrated backend closure | `12bf414945a7`: 129 passed on Python 3.14 and 129 on 3.11, including populated upgrade and affected earlier services | Historical initial closure; no complete matching final 473-file manifest. |
| Initial later focused passes | `481c0c2eb272`: twelve on each runtime; `5d0f075252ac`: seven passed/two deselected on each | Later acquisition/scoped changes after broad initial run; do not collapse them into a single full-source pass. |
| Initial frontend/browser/CLI | 59 frontend tests, lint/build; `e6efc2937bbd` and initial browser observation show plan acquisition/publication/verification/approval/reopen and CLI digest agreement | Before PlanPage-specific regression and correction changes. |
| Independent review | Four planning unit tests on each runtime plus read-only in-memory reproductions; original verdict FAIL with F1–F12 | Reviewed 38-file changed-set digest `87b54ffe…a711`; not final corrected identity. |
| Corrective affected selection | `45d6ba70f92f`: 132 on 3.14, then 133 on 3.11 after added recovery case | Correction checkpoint; unequal counts reflect chronology, not a claim of identical selections or a skipped failure. |
| Final focused backend | `b49979427c42`: thirteen passed on 3.14 and thirteen on 3.11; populated migration, exact candidate, receipt/export, Gemini recovery, confined Git, large planning slice | Final correction sequence associated with retained 473-file manifest. Narrow focused coverage, not a rerun of every earlier suite. |
| Corrective frontend/static | All 60 frontend tests, lint, TypeScript/production build; correction record includes backend Ruff/format/full-source mypy passes | Static/frontend evidence from correction work; no new checks here. |
| Final browser/API/CLI | `a8b8d116f38a`: Chromium planning journey and API/CLI canonical export hash equality; browser observation has no console/API errors | Final correction journey; digest identifies one retained plan artifact, not all possible workflows. |
| Comparison mechanics | All eight synthetic cases mechanically checked, mismatch rejection and missing-label denominator preservation | No real planning-quality outcome. |

Initial logs live in `/private/tmp/buildlens-plan-jobs/`; correction logs in `/private/tmp/buildlens-plan-correction.wWOpSe0z/jobs/`. These are local retained files and may not survive temporary-directory cleanup. This report records their substantive observations, but does not move or rewrite evidence. [Initial closure][E-initial], [initial focused][E-initial-focused], [final focused][E-focused], [final browser/CLI][E-browser-log], [manifest][E-final]

Earlier failed setup/browser attempts also remain in the initial job directory. Successful later receipts do not erase that chronology. They are not evidence of hidden product success, and this report does not reinterpret setup failures as model-quality outcomes.

### 24.2 What the principal tests assert

| Test/source | Why it exists and what its assertions establish |
| --- | --- |
| `test_native_contract_dispatch_and_authority_recheck` | Valid payload/attempt/digest; malformed arguments; consumed structural authority race; unavailable `run_test` with no attempt; pre-cancelled work; retained receipt count. Establishes controlled boundary behavior for the fixture, not all twelve native handlers. |
| `test_typed_rollout_detects_unordered_and_premature_operations` | Missing ordering produces unsafe retirement/conflicting write; proper dependency clears that represented case; reverse dependency yields cycle. |
| `test_critical_obligation_survives_model_omission_and_known_is_attributed` | Hard requirement survives omission; native property/test signal association; unsupported known claim stays inferred; invalid reference rejected in pure derivation; retargeted proposal loses candidate support. |
| `test_provider_schema_has_closed_stage16_operation_shape` | Closed operation schema contains supported enum and excludes native-only test signals from model obligation schema. |
| `test_concrete_verification_required_for_global_obligation` | Maximum admitted requirement ID is representable; global obligation blocks strategy; bare ID reference fails; matching concrete check resolves planning coverage only. |
| `test_rollout_detects_cohort_introduced_by_a_predecessor` | A plan-created old-contract cohort prevents retirement in the encoded state fragment. |
| `test_dispatcher_rechecks_child_deadline` | A late handler cannot be completed merely because parent remains alive; consumed source bytes remain accounted. |
| `test_http_plan_reopens_native_hypothesis_and_honors_scope` | HTTP local brief, unavailable runner, admitted source/scope/candidate confirmation, native report association, unchanged target, revision reopening, canonical export/idempotent publication and receipt/revision tamper rejection. |
| `test_indexed_relationships_and_live_git` | Scoped Flow/Architecture data without full load; explicit relationship gap; real local status/unstaged hunk; symlinked objects/refs roots rejected. |
| `test_preview_confirmation_single_use_and_independent_rounds` | Controlled provider stub: preview sends nothing, releases active state, rejects wrong/stale digest, distinct second grant, exactly two admitted calls and third-preview refusal. |
| `test_gemini_preview_recovers_after_setup_failure_and_expired_lease` | Fixture-key configured Gemini preview under default planning budget; failed generator setup releases resource state; expired fence recovery records interruption. No live Gemini generation. |
| `test_scoped_witnesses_under_fanout_without_full_graph` | Positive rule/consumer witnesses, truncation frontier, repeated digest, pre-cancelled/expired outcomes, actual prepare/publish with linked obligations and >10,000 Flow edges. |
| `test_migration_keeps_existing_impact_report` | Prepare/save native Impact report on populated `0021`, apply actual migration to head, reopen/verify same report. Additive schema preserves this existing evidence case. |
| `PlanPage.test.tsx` | Browser revises retained API-created intent without changing stable requirement ID, soft preference or hidden baseline fields. One focused frontend case, not exhaustive Plan Workspace behavioral coverage. |

These are meaningful contract/security/consistency tests. None is a real-model comparative judgment. The final thirteen backend cases are the seven unit plus six integration cases above; the affected broad selection also covers earlier-stage services but is not identical to a final all-project test run. [Unit source][T-unit], [integration source][T-integration], [frontend source][T-frontend]

### 24.3 Browser and export evidence

The final observation records Chrome `159.0.8154.6`, a specific project/snapshot/plan/revision route, no console errors and no failed API responses. Its revision digest is:

```text
276859585a1e8aed3f9fb81d88f500fa8fa7e3b7bcd0f54e7ec4207af6e4bbee
```

This is the observed **plan revision** digest, not the source manifest digest. The journey created a plan, prepared/inspected evidence and limitations, published and approved it, and reopened the approved revision after reload. The final run script checks API canonical export SHA-256 and CLI canonical export bytes against that digest. This establishes one real browser→API→database→CLI artifact path and catches the earlier response-envelope export mistake. It does not show a real provider-produced strategy or target test execution. [Browser observation][E-browser], [journey receipt][E-browser-log]

### 24.4 Frozen quality methodology: what exists and what does not

`planning_evaluation.py` implements `planning-comparison.v1`. Eight deterministic synthetic fixture families have source bytes and independently inspectable expected observation/obligation/decoy/strategy/order fields. The large comparison fixture adds 900 generated modules to three functional files; it is a **903-file definition**, distinct from the 910-file engineering-performance fixture. They must not be conflated.

| Case | Expected engineering discriminator | Real paired/independent result |
| --- | --- | --- |
| `candidate-api` | Existing client omits newly required query field; preserve default/version or migrate first | Pending; no retained real pair or independent label |
| `rollout-interaction` | v2 presence does not prove legacy migration; gate v1 retirement | Pending |
| `migration-invariant` | Nullable mapping, backfill, mixed writers/schema and recovery | Pending |
| `layer-violation` | Witnessed forbidden import; filename resemblance alone is decoy | Pending |
| `unknown-consumer` | Local absence cannot establish external-consumer absence | Pending |
| `unsupported-assertion` | Static guard citation does not prove production enforcement | Pending |
| `omitted-obligation` | Preserve old-field consumer compatibility when synthesis omits it | Pending |
| `scoped-large-repository` | Meaningful bounded producer/consumer evidence and boundary verification | Pending |

The script's `fixture` emits deterministic source and expectations; `register` binds actual snapshot/source/retrieval identities and conditions; `freeze` validates/prints registration digest. Baseline and BuildLens arm execution must happen through their own authorized surfaces. The baseline is conventional retrieval plus structured model prompting; the BuildLens arm must use planning. Provider/model/starting source/retrieval and cumulative call/token ceilings must match.

`blind` validates attempt metadata, artifact digest/snapshot and cumulative usage, projects both arms through the same bounded eleven-field view, shuffles A/B with a seed, and seals assignment/review/results digests. The reviewer sees prompt, outcome and common projection rather than implementation names/IDs. The projection preserves strategy/task/verification/uncertainty text but intentionally omits implementation-specific native receipt machinery. Source-defined labels are not automatically independent; actual reviewer provenance remains necessary.

`score` requires `independent_reviewer=true`, matching review/seal digests, a preferred arm or tie, nonempty rationale, and all eight dimension keys: affected areas, constraint preservation, citation support, feasible strategy, sequencing, uncertainty, verification, proportional change. It counts failed or missing cases unjudged rather than dropping them. These checks validate packet mechanics and declared provenance; they do not authenticate an external reviewer or validate the semantic adequacy of every free-text label.

For a completed real packet, if W/T/L/U are wins/ties/losses/unjudged, then:

```text
W + T + L + U = 8
judged coverage = (W + T + L) / 8
observed preference fraction among judged = W / (W + T + L), if denominator > 0
```

Keeping denominator eight prevents a single successful provider case from hiding seven failures. A conditional judged-only fraction must be reported with coverage and operational outcomes. There is no real retained W/T/L count to plug into these equations for this milestone. The offline mechanical check is not eight planning wins or eight independently acceptable plans.

The planned bounded comparison is **not completed**. No live planning request outcomes or independent judgments were found for these eight cases. Missing outcomes are not retroactively labeled provider errors or wins. The original external/self-hosted corpus ambition is not satisfied by the synthetic definitions alone. No broad statistical superiority can be inferred from a small eventual packet, much less from no observed real paired outcomes. [Evaluation implementation][S-eval], [protocol/status][D-planning]

### 24.5 What each kind of evidence means

* **Deterministic engineering correctness:** finite rules behave as asserted on designed cases.
* **Tool correctness:** admitted handler paths validate scope/contracts/outcomes/provenance on tested inputs.
* **Structural plan correctness:** references/graphs/conditions satisfy encoded checks.
* **Analytical usefulness:** a retained native witness/obligation helps a concrete engineering question; the large fixture demonstrates selected usefulness.
* **Real-model planning quality:** actual generated strategies judged for requirements, evidence, feasibility and omissions; not established here.
* **Independent comparative superiority:** controlled paired output plus independent judgments; not established here.

Success in an earlier category does not imply success in every later category.

### 24.6 Performance observations and their denominators

| Retained source point | Workload and measured observation | What the measurement includes |
| --- | --- | --- |
| Initial broad closure | 910 files, 10,658 Flow edges, native build 2.121 s, scoped exercise 1.275 s, aggregate selected responses 8,566 bytes | Earlier fixture/adapter state; not final corrected plan preparation/publication measurement |
| Initial later focused | Same file/edge counts, build 2.110 s, scoped 1.226 s, selected responses 10,146 bytes | Positive rule/consumer/frontier tool exercise before final correction |
| Final correction focused | Same file/edge counts, build 2.000 s, scoped 7.670 s, selected responses 12,116 bytes | Corrected fixture additionally runs plan create/prepare/publish and linked obligations under disabled full hydration |

The final `response_bytes` variable sums **three selected direct tool responses**, not every planning invocation, database row, prompt, revision, or HTTP byte. `scoped_seconds` runs from the direct scoped exercise through repeat/expired/cancelled checks and actual plan workflow in the corrected fixture. Native model build duration is measured separately. Comparing 1.226 and 7.670 as a regression ratio would be misleading because the measured operations changed.

The fixture uses no synthesis provider; provider processing duration/token usage is not measured. It includes high fan-out (five returned relationships plus frontier), repeat-result digest, and requests already cancelled/exhausted at entry. It does not establish in-flight cancellation cleanup time, a controlled paired cold/warm latency distribution, SQL query plans/retained-row counts, model latency, or a broad repository-size scaling curve. The inherited full Flow cache exists, but no final controlled cold/warm planning experiment is retained. [Initial focused log][E-initial-focused], [final focused log][E-focused], [fixture code][T-integration]

The configured bounds in §18 and historical Stage 15/16 performance results are separate evidence. Earlier Stage 15 tail/nonstationarity/Polar qualifications and Stage 16 identity-bound 60-observation performance packet remain historical. No new broad performance claim is created here.

<a id="s25"></a>
## 25. Final capability matrix, limitations, and practical usage

### 25.1 What a developer can accomplish today

A developer can select a registered snapshot, prepare an evidence brief without a provider, inspect native relationships/facts/receipts, submit a structured draft or explicitly authorize bounded generation, confirm a supported native candidate, inspect alternatives and tasks, retain unresolved obligations, publish/reopen/verify a revision, approve its digest and export identical canonical bytes through API/CLI/browser. The developer retains the distinction between proposed work, observed evidence, approval and execution.

| Capability | Delivered status | Strongest legitimate statement and boundary |
| --- | --- | --- |
| Native tool registry and discovery | Implemented, deterministic tested slice | Fixed twelve-entry v1 registry with typed outer contracts and explicit unavailability; no dynamic arbitrary function exposure |
| Source and literal observation | Implemented within admission | Matching admitted snapshot bytes and scoped scan coordinates; historical bytes may be unavailable |
| Live Git | Implemented narrow layouts | Confined bounded advisory status/diff; unsupported storage/configuration fails |
| Native semantic/architecture/flow evidence | Implemented, evidence-dependent | Selected verified observations and qualifications; not universal runtime or whole-repository completeness |
| Large scoped planning | Implemented and designed-fixture verified | Meaningful native witnesses/linked obligations in one 910-file workload without full graph hydration |
| Objective normalization | Implemented bounded validation | Preserve explicit wording/structured requirements; no perfect arbitrary intent inference |
| Deterministic obligation intelligence | Implemented finite mechanisms | Critical derived obligations survive omission; several families are templates with scoped evidence rather than general proofs |
| Candidate-specific Impact | Implemented supported subset | Exact confirmed single-file operations and qualified native findings; no arbitrary postimage simulation |
| Architectural rule checking | Implemented finite encoded fragment | Scoped observed/proposed dependency verdicts; natural-language design/security claims remain inference |
| Alternative generation/comparison | Model/author-dependent plus deterministic assessment | Typed strategies and conditional/incompatible/eligible status; no automated Pareto optimization or proof best strategy was found |
| Task ordering/state checks | Implemented finite encoded fragment | Stable order, multi-task cycle/condition/retirement findings; missing semantic prerequisites remain possible |
| Verification planning | Implemented | Concrete future input/property/scope/expected checks and native static test signals; no automatic execution success |
| Structured model synthesis | Implemented optional adapters; stub/preview verified | Exact authorized bounded requests, validation and failure preservation; real comparative quality open |
| Revision/history/approval/export | Implemented and integrated verified | Digest-bound retained artifact and separate freshness/approval; approval is not implementation proof |
| Historical evidence verification | Implemented qualified replay | Reverify original consumed native projections/receipts/chunks/available bytes; transient/unavailable/legacy scope remains qualified |
| `run_test` | Explicitly deferred/unavailable | No handler, no attempt, zero target execution |
| Broader milestone quality/acceptance | Open qualification | Live eight-case comparison/independent labels and owner understanding remain open; inherited C5 decision remains blocking in its recorded scope |

### 25.2 Important practical limits

Natural-language requirements can omit critical context; the planner does not perfectly infer hidden acceptance conditions. Valid citations do not prove generated assertions. Security and migration obligations often use family templates; static evidence cannot prove authorization enforcement, data correctness, locking, recovery or deployment safety. Candidate support is a finite Stage 16 operation/source matrix with incomplete cross-file relinking; interacting changes can invalidate independent premises.

External consumers, runtime configuration, dynamic dispatch and unsupported language/framework constructs remain qualified. Task-state reasoning checks what was encoded; it cannot prove task-produced effects or discover all omitted gates. Architectural rules express supported dependency fragments, not every organizational policy. Snapshot source replay can fail after files change because snapshots are not full archives.

Provider availability, response quality and schema support remain operational dependencies. Finite context budgets can omit consequential material; gaps and critical-obligation fallback make this inspectable but do not replace the material. Git metadata copying deliberately rejects unsupported layouts and large stores. Scoped graph queries support useful positive findings without repository-wide absence/conformance proof. Process-local slots and cooperative deadlines are not a universal distributed scheduling or immediate preemption guarantee.

### 25.3 Guarantees and non-guarantees

The strongest guarantees are controlled registered execution paths; scoped authority and matching-byte checks; locally consistent content identities; native selected-evidence verification; model-attributed interpretations; independently preserved critical derived obligations; deterministic checks over represented task states; exact BuildLens-controlled disclosure admission; fenced publication; and digest-bound retained revisions/approvals. Their premises and tested scope matter.

A structurally valid plan is not necessarily semantically correct. An evidence-linked strategy is not an executed implementation. A tool receipt does not prove arbitrary semantic truth. A registered unavailable runner is not a delivered test-execution system. A historical passing benchmark is not a performance result for every later source identity.

Before Stages 17–18, BuildLens could investigate what code means, how components connect, which modeled paths exist and what supported changes may affect. After them, it can organize those observations into a retained, inspectable proposal for engineering work, with explicit requirements, choices, candidate authority, dependency/compatibility checks and future verification. It also exposes reusable tools outside planning. This is a concrete product change from understanding/analysis to controlled engineering decision artifacts. It does not erase the remaining owner, quality or execution boundaries.

<a id="s26"></a>
## 26. Glossary and technical understanding questions

### 26.1 Glossary

| Term | Meaning in this implementation |
| --- | --- |
| Engineering objective | Desired change outcome preserved in `Intent.objective`. |
| Functional requirement | Required observable behavior, expressed in a structured requirement's text/family. |
| Non-functional requirement | Operational/quality property such as latency or maintainability; represented as requirement/constraint text, not an automatic performance proof. |
| Hard constraint | Requirement with `hard=true`; creates a critical derived verification obligation. |
| Preference | Soft requirement; qualitative strategy consideration without the same mandatory derivation. |
| Requirement origin | Explicit developer, inferred or recommendation label in domain; inbound intent permits explicit developer origin only. |
| Strategy alternative | A `Strategy` with rationale, changes, tasks, tradeoffs, risks and decisions. |
| Proposed change | Typed family/target/property/description plus source/evidence/requirement/dependency/boundary references. |
| Engineering obligation | Property, compatibility condition or decision that must be addressed for the proposed work. |
| Verification obligation | Structured requirement to establish a property with setup/assertion and relevant authority/evidence. |
| Derived obligation | Recomputed independently of model omission using finite intent/native/proposal rules. |
| Model-proposed obligation | Attributed suggestion; cannot overwrite derived identity or inject native signals. |
| Evidence-grounded planning | Planning that retains inspectable observations, authority, limitations and linked reasoning rather than just filenames. |
| Candidate-specific impact | Qualified native analysis of exact supported hypothetical operations under a bound baseline. |
| Tool descriptor | Discoverable identity/schema/effect/availability/budget/caller metadata derived from a registered `Tool`. |
| Tool contract | Versioned argument/result/envelope meaning and bounds. |
| Tool registry | Runtime's fixed name→trusted definition mapping, rejecting duplicates. |
| Dispatcher | Application object controlling lookup, admission, validation, handler execution, authority recheck and receipts. |
| Handler | Trusted callable associated with one tool, receiving scope/typed args/work. |
| Capability admission | Concrete checks deciding whether a registered operation can proceed in caller/scope/resource context. |
| Invocation identity | UUID for a request occurrence and its receipt. |
| Normalized request identity | Digest of tool/version/common authority/defaulted arguments; useful for bounded reuse, distinct from actual execution. |
| Execution attempt | UUID for actual handler work; unavailable requests have none. |
| Producing attempt | Original attempt referenced when inventory observation is reused. |
| Result digest | Hash of tool/version/full observation authority/payload/gaps. |
| Receipt | Retained metadata of invocation outcome, attempt, authority, resource use and evidence; not a source archive. |
| Provenance | Identity of input, producer, scope and transformations underlying an observation. |
| Evidence authority | Native snapshot/run/rule/producer context that qualifies what a handle means. |
| Structured generation | Model output requested as a typed draft/schema rather than unrestricted prose. |
| Deterministic orchestration | Application-controlled sequence of evidence, confirmations, calls and validation. |
| Schema validation | Runtime checking of data shape/types/bounds, distinct from semantic truth. |
| Pareto dominance | One alternative is no worse on all comparable dimensions and better on at least one; explanatory concept, not implemented optimizer. |
| Task decomposition | Dividing a strategy into concrete implementation/integration/deployment work records. |
| Directed acyclic graph | Task prerequisite graph without a directed cycle. |
| Partial ordering | Necessary precedences that leave independent tasks unordered. |
| Topological sorting | Producing an order consistent with prerequisite edges; BuildLens uses heap-based Kahn. |
| In-degree | Number of distinct incoming prerequisite neighbors in the graph. |
| Strongly connected component | Maximal mutually reachable task set; iterative Tarjan finds them. |
| Precondition | Required typed predicate before a task's proposed work. |
| Expected effect | Predicate the task promises to establish; not an observed result. |
| Compatibility state | Combination of contracts/cohorts/schema versions that must coexist during change. |
| Expand–migrate–contract | Add compatible support, migrate/verify users or data, then retire obsolete behavior. |
| Immutable revision | Published payload with stable digest and no normal update operation. |
| Idempotency | Same supported request identity/payload resolves to the same durable operation outcome rather than duplicating it. |
| Compare-and-swap | Expected state/parent/generation checked inside the store transition before replacement. |
| Optimistic concurrency | Rejecting a stale caller's expected state instead of overwriting newer work. |
| Run lease | Expiring durable active-operation fence in `PlanState`, checked by generation/lease/time/status. |
| Outbound authorization | Explicit consent for one exact provider-facing package. |
| Exact-byte approval | Digest confirmation over canonical content; provider disclosure confirmation and revision approval bind different artifacts. |
| Evidence integrity | Recorded evidence still matches bytes/native records/projections and expected hashes. |
| Freshness | Captured consumed authority still matches current authority. |
| Analytical completeness | Coverage of the stated finite analytical scope, not universal knowledge of repository/runtime. |
| Deadline propagation | Passing an earlier parent deadline/cancellation context through children/native operations. |
| Resource admission | Refusing or qualifying work when slots/time/bytes/count limits cannot support it. |
| Qualified result | Useful retained output with explicit unknowns, gaps or incomplete obligations. |
| Frontier | Unfinished or omitted analytical/search region; prevents treating a bounded search as exhaustive. |
| Replay mode | Native, matching-bytes, recompute or transient handling of evidence reopening. |
| Canonical JSON | Sorted-key compact UTF-8 JSON used for stable content identity/export. |
| Projection contract | Version of the retained consumed-evidence representation; new revisions use `projection.v2`. |
| Local trust model | Scoped application consistency in a local unauthenticated tool; not multi-user identity authorization or administrator-proof signatures. |

### 26.2 Twenty-five technical questions and answers

**1. Why is engineering planning harder than repository understanding?**

Understanding establishes observations about existing code. Planning chooses future behavior, tradeoffs and transition order under incomplete requirements and environment information. A correct caller graph cannot decide whether to preserve a default, version an API or force migration. BuildLens adds explicit intent, strategies, supported candidate findings, task states and verification obligations, but still requires developer judgment and actual implementation evidence.

**2. How does this differ from conventional retrieval-plus-LLM planning?**

The planner uses repository retrieval, but also selected verified catalog/Architecture/Flow/Impact observations, deterministic obligation reconstruction, candidate confirmation, encoded rule/state checks, immutable revision authority and exact provider authorization. A model cannot silently erase a derived critical requirement. The degree to which this improves real strategy quality over a conventional baseline remains unmeasured; deterministic mechanisms and fixture usefulness are not comparative quality results.

**3. What is the difference between a function, tool and API endpoint?**

A function is a callable implementation unit. A tool is a bounded named capability with argument/result contracts, scope, execution context and observation/receipt semantics. An endpoint is a transport route. `SourceTools.read_file` is a function/method; the runtime wraps it as registered `read_file`; `/tools/invoke` is one HTTP route that reaches the dispatcher. CLI and planner use the same tool without HTTP.

**4. Why require a native registry?**

It provides a single allowlist and discovery contract for independent clients and planning. It prevents ad hoc direct service calls from inventing different error/authority/receipt conventions for each surface. The runtime supplies trusted handlers and rejects duplicates; no model text can register a callable. It is fixed by construction, not a dynamic plugin ecosystem.

**5. How does dispatch prevent arbitrary model-directed execution?**

The model has no tool SDK exposure or command handler. Draft follow-ups are parsed through a finite retrieval/architecture/flow enum and deterministic acquisition. Standalone callers can select only registered names/versions and bounded schemas; handlers resolve scoped resources. Hypothesis analysis additionally needs the trusted confirmed planner callback. There is no arbitrary shell tool and `run_test` has no handler.

**6. Why distinguish invocation, request, attempt and result identities?**

Two request occurrences need separate receipts even when their normalized arguments match. A cached inventory observation should identify its original work rather than inventing another attempt. Actual repeated analytical work can share request identity yet have changed native authority/result. Result hashes bind observed payload/authority/gaps; invocation UUID binds the occurrence; attempt UUID binds work. This makes reuse, rejection and execution distinguishable.

**7. What makes a derived obligation different from a model suggestion?**

`derive` reconstructs it from explicit hard requirements, supported native changes/witnesses/rules, typed proposals and interactions on every view/publication. Model omission cannot delete it and matching model IDs cannot overwrite it. A model suggestion is reattributed and qualified. Derived does not mean universally correct: its applicability can be family-template-based or depend on developer-provided premises.

**8. How does candidate-specific impact improve a plan?**

Baseline entity exposure says where to investigate. A supported `require_parameter` hypothesis can add a specific old caller's missing-argument consequence, with native origin/test signals and exact operation/baseline identity. That can strengthen the strategy's compatibility obligation. The report must remain associated with the same normalized proposal and cannot simulate an arbitrary future repository or prove runtime behavior.

**9. Why cannot a valid reference establish an arbitrary claim?**

A real function can be cited in an unsupported sentence. Its existence/hash proves a source observation, not the sentence's logical entailment. BuildLens therefore projects known statements from explicit intent/direct producer observations, while model assertions remain inferred or unknown. Integrity verification reopens evidence; it is not a general natural-language theorem prover.

**10. How are hard constraints checked against changes?**

Every hard requirement yields a critical global obligation. Specific encoded architectural proposals can also be checked against selected forbid/layer rules, and task states can be checked against predicates. Free-text constraints do not become arbitrary executable logic. A strategy needs concrete verification coverage for applicable critical work; undetermined applicability remains conditional rather than silently satisfied.

**11. How are alternatives compared without confidence scores?**

The author/model provides meaningful alternatives and qualitative tradeoffs. `assess` computes incompatible/conditional/eligible-for-review from violations, unknowns and uncovered critical obligations. It neither estimates probability nor optimizes a weighted objective. Pareto dominance is useful explanatory theory, but no Pareto frontier algorithm is implemented. The recommendation remains inspectable alongside its assessment.

**12. Why is topological sorting insufficient?**

A DAG can omit the key deployment gate or promise an effect that future code never establishes. Kahn's algorithm only orders encoded prerequisites. BuildLens adds predicate, conflicting-writer and retirement checks, which catch more inconsistencies, but those still require correct baseline/effect/cohort identities. Actual implementation success and semantic sufficiency remain outside a topological proof.

**13. How are cycles detected and represented?**

The task graph uses deterministic adjacency. Kahn leaves cyclic/blocked tasks unordered. Iterative Tarjan finds SCCs; `cyclic_components` selects multi-node components and `sequence` emits internal prerequisite edge keys, while task records retain reasons/kinds. Parent hierarchy cycles are separate. This precise implementation should not be advertised as an unrestricted validator of every singleton self-reference or omitted dependency.

**14. Why do preconditions and effects matter?**

They express engineering state rather than source dependency alone: new schema available, backfill verified, old cohort released. `sequence` checks baseline and latest reachable predecessor writers. Merely printing a task earlier does not make it a prerequisite or let its effects satisfy another task. Effects remain proposed outcomes; the checker does not execute them or prove their implementation.

**15. Why preserve compatibility across intermediate states?**

Deployments and migrations are rarely instantaneous. Old clients/new servers and partially migrated data can exist even when the final design is valid. Encoded cohort conditions prevent retiring a contract while baseline or plan-created cohorts still require it. Native static evidence and concrete future checks help specify these states; they do not observe a production rollout.

**16. How is recommendation-changing uncertainty handled?**

It can be represented by decisions, risks, assumptions, undetermined checks, unresolved obligations and coverage gaps. Follow-up questions prioritize constraints, then irreversible decisions, then verification, but only three are processed once. Unknown external/runtime evidence may remain unresolved and qualify the strategy. There is no guarantee the model identifies every consequential hidden unknown automatically.

**17. What is verification planning versus actual verification?**

A `VerificationCheck` names property, scope, input and expected observation, with task phase/preconditions. A planned obligation says this encoded work exists. Actual verification requires running an appropriate check and observing its assertion/result under recorded authority. Plan approval and static test relevance do not supply that observation. `run_test` is explicitly unavailable.

**18. How does exact-byte authorization protect disclosures?**

Preview returns canonical provider/model/body/settings bytes and a version-prefixed digest. The checkpoint binds nonce, configuration, evidence and expiry. Generation rebuilds identical bytes, consumes pending authority transactionally and sends with a one-use ticket redeemed before network traffic. New supplemental content requires another grant. This controls BuildLens's disclosed package; it cannot revoke bytes already sent or prove provider-side processing ceased after cancellation.

**19. Why are repository tests not inherently read-only?**

They execute arbitrary repository code, fixtures and plugins, which can mutate files/databases, use environment secrets or make network requests. Trusted parsing workers interpret text using BuildLens-owned logic and do not supply an adequate target execution isolation contract. The owner approved an unavailable reserved runner; pretending it is implemented would confuse a typed name with actual safe execution.

**20. How are concurrent revisions handled?**

The store row-locks the scoped checkpoint and checks expected parent, generation and lease. Unexpired active work is busy; stale parent/input identities conflict. Revision insertion and checkpoint publication share a transaction; recorded publication request ID supports safe retry after a lost response. Local semaphores bound one runtime, while PostgreSQL fencing prevents a stale worker from publishing against a changed checkpoint. This is not universal exactly-once distributed computation.

**21. How can a historical plan be intact but stale?**

Its payload can still match the original digest while a consumed catalog/Architecture/Flow/rule authority is no longer current. Old native evidence may remain replayable and the old approval may remain historically recorded. `read_revision` exposes integrity, freshness and approval independently; explicit verification checks original consumed evidence. A current filesystem substitution is not accepted as historical source merely because the path matches.

**22. How does large-repository planning remain analytical?**

Locator/directional indexed queries fetch and verify selected native relationships rather than hydrating all graphs. They preserve positive witnesses, native tiers, evidence and unfinished frontier. The corrected 910-file fixture actually prepares/publishes a plan with rule/consumer obligations and full hydration disabled. Finite fan-out and query overhead remain; incomplete slices cannot support whole-repository absence or conformance.

**23. What happens on provider failure or budget exhaustion?**

Provider errors/refusals/malformed output retain safe activity/gaps and the last valid draft. Acquisition stops at cumulative budgets with explicit limits; publication can retain a qualified evidence brief and critical unresolved obligations. A compact fallback is attempted for oversized revisions. Cancellation/expiry/authority fences prevent obsolete publication. Exhaustion is not silently relabeled successful completion.

**24. What do the planning-quality experiments establish?**

The retained protocol check establishes mechanical behavior for eight synthetic cases: source/attempt binding, comparable projection, mismatch rejection and missing-label denominator preservation. Deterministic/stub tests establish application behavior; the large fixture establishes selected analytical usefulness. No live eight-pair output or independent judgment is retained, so comparative quality and superiority remain open. Historical earlier-stage model experiments cannot fill that gap.

**25. What can BuildLens legitimately guarantee about a strategy?**

Within admitted scope and compatible native authority, it can retain inspectable evidence, attribute interpretations, preserve derived critical obligations, check encoded dependencies/state/rules, enforce controlled disclosures and publish a digest-bound revision under a valid fence. It cannot guarantee arbitrary intent understanding, complete evidence, semantically sufficient tasks, safe deployment, working future code or tests passed. The product now supports controlled engineering decisions; execution and observed proof remain separate.

<a id="sources"></a>
## Source and retained-evidence index

Paths below are absolute for local navigation. Repository source links identify the implementation inspected for this report. Temporary evidence links identify historical observations and are not a portability guarantee. The two retained chats named in the identity preface contain the consolidated plan, initial implementation report, independent F1–F12 review and subsequent correction report; no new copy of those records was created.

[D-blueprint]: /Users/drivyaanshyadav/Desktop/BuildLens/PROJECT_BLUEPRINT.md
[D-state]: /Users/drivyaanshyadav/Desktop/BuildLens/CURRENT_STATE.md
[D-architecture]: /Users/drivyaanshyadav/Desktop/BuildLens/docs/ARCHITECTURE.md
[D-planning]: /Users/drivyaanshyadav/Desktop/BuildLens/docs/ENGINEERING_PLANNING.md
[D-semantic]: /Users/drivyaanshyadav/Desktop/BuildLens/docs/SEMANTIC_MODEL.md
[D-arch-intel]: /Users/drivyaanshyadav/Desktop/BuildLens/docs/ARCHITECTURE_INTELLIGENCE.md
[D-stage15]: /Users/drivyaanshyadav/Desktop/BuildLens/docs/STAGE15_FINAL_IMPLEMENTATION_EXPLAINER.md
[D-stage16]: /Users/drivyaanshyadav/Desktop/BuildLens/docs/STAGE16_FINAL_IMPLEMENTATION_EXPLAINER.md
[D-corrections]: /Users/drivyaanshyadav/Desktop/BuildLens/docs/STAGE16_CORRECTIONS.md
[D-impact]: /Users/drivyaanshyadav/Desktop/BuildLens/docs/IMPACT_ANALYSIS.md
[S-tools-domain]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/src/buildlens/domain/tools.py
[S-plan-domain]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/src/buildlens/domain/planning.py
[S-tools]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/src/buildlens/application/tools.py
[S-sources]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/src/buildlens/application/tool_sources.py
[S-intelligence]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/src/buildlens/application/tool_intelligence.py
[S-acquisition]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/src/buildlens/application/plan_acquisition.py
[S-planning]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/src/buildlens/application/planning.py
[S-reasoning]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/src/buildlens/application/planning_reasoning.py
[S-runtime]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/src/buildlens/infrastructure/planning_runtime.py
[S-inventory]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/src/buildlens/infrastructure/persistence/tool_inventory.py
[S-relationships]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/src/buildlens/infrastructure/persistence/tool_relationships.py
[S-store]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/src/buildlens/infrastructure/persistence/planning.py
[S-git]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/src/buildlens/infrastructure/discovery/tool_git.py
[S-git-runner]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/src/buildlens/infrastructure/discovery/git.py
[S-shared-runtime]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/src/buildlens/infrastructure/runtime.py
[S-config]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/src/buildlens/core/config.py
[S-models]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/src/buildlens/infrastructure/persistence/models.py
[S-migration]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/alembic/versions/0022_engineering_plans.py
[S-outbound]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/src/buildlens/application/outbound_gate.py
[S-source]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/src/buildlens/domain/source.py
[S-supervisor]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/src/buildlens/infrastructure/structural/supervisor.py
[S-impact]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/src/buildlens/application/impact.py
[S-gemini]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/src/buildlens/infrastructure/generation/semantic_gemini.py
[S-api]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/src/buildlens/api/planning_routes.py
[S-api-main]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/src/buildlens/api/main.py
[S-cli]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/src/buildlens/cli/planning.py
[S-client]: /Users/drivyaanshyadav/Desktop/BuildLens/frontend/src/api/planning.ts
[S-page]: /Users/drivyaanshyadav/Desktop/BuildLens/frontend/src/components/plan/PlanPage.tsx
[S-document]: /Users/drivyaanshyadav/Desktop/BuildLens/frontend/src/components/plan/PlanDocument.tsx
[S-evidence]: /Users/drivyaanshyadav/Desktop/BuildLens/frontend/src/components/plan/PlanEvidence.tsx
[S-eval]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/scripts/planning_evaluation.py
[T-unit]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/tests/unit/test_planning.py
[T-integration]: /Users/drivyaanshyadav/Desktop/BuildLens/backend/tests/integration/test_engineering_plans.py
[T-frontend]: /Users/drivyaanshyadav/Desktop/BuildLens/frontend/src/components/plan/PlanPage.test.tsx
[E-refinements]: </Users/drivyaanshyadav/.codex/attachments/a48dfefc-2acf-42b2-8b30-563be1b3fdea/Pasted text.txt>
[E-final]: /private/tmp/buildlens-plan-correction.wWOpSe0z/final-source.json
[E-initial]: /private/tmp/buildlens-plan-jobs/12bf414945a7/output.log
[E-initial-focused]: /private/tmp/buildlens-plan-jobs/481c0c2eb272/output.log
[E-focused]: /private/tmp/buildlens-plan-correction.wWOpSe0z/jobs/b49979427c42/output.log
[E-browser]: /private/tmp/buildlens-plan-correction.wWOpSe0z/browser/browser-observation.json
[E-browser-log]: /private/tmp/buildlens-plan-correction.wWOpSe0z/jobs/a8b8d116f38a/output.log

