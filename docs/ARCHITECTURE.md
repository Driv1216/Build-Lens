# BuildLens architecture

BuildLens is a modular monolith. React/Vite calls FastAPI; PostgreSQL is authoritative. Snapshots,
structural analysis and processing are explicit user operations; embedding preparation is a separate
persistent operation. Analysis never imports or executes repository modules; only an approved Build
verification runs project code, inside its virtual machine. The sections below follow the stages in
order. The December 2026 changes across all of them are in
[ARCHITECTURE_OVERHAUL.md](ARCHITECTURE_OVERHAUL.md).

## Boundaries

- `domain` owns immutable observations, stable identities, producer contracts, eligibility,
  shared decoding, source coordinates, and content screening.
- `application` owns use cases and typed store, reader, inspector, and analyzer ports. It must not
  import SQLAlchemy, FastAPI or infrastructure. `tests/unit/test_architecture_boundaries.py` enforces
  this and lists the known violations: five infrastructure imports, LangGraph and LangSmith in
  `agent_runtime`, and SQLAlchemy in `embeddings`. That list may only shrink.
- `infrastructure` implements PostgreSQL stores, inventory, bounded Git invocation, secure POSIX
  traversal, supervised execution of trusted BuildLens readers/parsers/processors, and an optional
  offline Sentence Transformers worker.
- `api` wires concrete dependencies, calls public service methods, and converts domain/query DTOs
  to validated responses. `core` supplies validated environment configuration; `cli` supplies
  operational checks and retained-storage diagnostics.

Operations read and produce observations outside publication transactions. Trusted reusable
workers have parent-enforced deadlines and byte progress accounting; timeout/crash terminates
and replaces the worker. They are synchronous operation helpers. Queued work is separate: an opt-in
worker process runs jobs from PostgreSQL ([BACKGROUND_JOBS.md](BACKGROUND_JOBS.md)).

## Persistence and publication

Projects own snapshots (`project_versions`) and artifact path identities. Snapshot artifacts
record relative locators, inventory/ignore outcomes, root identity, and exact-byte fingerprints.
Structural runs own per-artifact outcomes, lexical symbols, and unresolved imports. Processing
runs own artifact outcomes and exact source chunks. Stable symbol identities belong to a
project's artifact identity; observation UUIDs belong to one retained run.

Publication locks the snapshot row and checks captured authority. Structural persistence writes
analysis, artifacts, identities, symbols and evidence in bulk (`infrastructure/persistence/bulk.py`)
and locks the snapshot row only for the final authority check. Processing
persists its run before outcomes and chunks. Active pointers change only inside a successful
transaction. Failed attempts remain separate from usable evidence. A competing attempt is retained
as superseded and cannot overwrite changed authority. Returned observations contain persisted
revisions and assigned identities.

Composite foreign keys enforce ownership across snapshots, identities, dependencies, and
chunk-symbol associations. Forward migrations `0006` and `0007` quarantine old derived runs and
clear usable active pointers without deleting history. Clean legacy constraints are validated;
legacy violations remain under `NOT VALID` constraints that still enforce new writes. The CLI
reports pending validation. Stage 4 downgrade refuses multiple retained runs before destructive
changes rather than deleting history to fit its earlier model.

## Incremental evidence

Reuse requires compatible versioned producer contracts, verified snapshot bytes, current
eligibility, and the same artifact identity. Contracts cover fingerprinting, reader policy,
parser/runtime, decoding, chunk boundaries, and screening. Python declarations reuse identical
observations' stable identities. Changed source continues only unique lexical declaration slots;
ambiguous slots receive new identities. Compatible current-snapshot evidence precedes the
predecessor baseline. Every reused observation is rebound to its current artifact, snapshot, and
run, with predecessor observation IDs retained solely as provenance.

Python chunks depend on equivalent required artifact structure, including stable declaration
identities and source coordinates. Reanalysis with equivalent evidence leaves processing fresh;
changed required evidence or incompatible contracts makes it stale. A run UUID change alone is
insufficient to make content stale. This is snapshot-qualified freshness, never a claim about
current filesystem bytes.

Chunk keys combine artifact identity, producer contract, distinct logical-unit anchor, part index,
and content hash. Absolute line offsets are excluded. Python residual anchors include neighboring
declaration identities and occurrence numbers. Markdown anchors distinguish repeated headings;
JSON paths retain member order and duplicate-member occurrences. TOML uses standard-library
validation and a quote-aware boundary scan. YAML uses bounded safe node composition without
constructing application objects. Unsupported units receive fallback diagnostics.

Shared decoding respects Python encoding declarations and BOMs. LF, CRLF, CR, and Unicode
coordinates refer to exact decoded source slices, without newline normalization. Generic splitting
tries paragraph, line, whitespace, then character boundaries. Empty sources have no empty chunks.

## Persistent vector evidence

Stage 7 reads only current content through Stage 5's shared compatibility, quarantine, and
structural-dependency freshness rule. Preparation streams bounded pages in locator/ordinal/UUID
order and verifies every exact UTF-8 slice. The logical key covers the full embedding contract,
stable chunk key, and input hash. Compatible retained observations are copied into new immutable
per-run rows with new observation UUIDs and explicit reuse provenance; only misses reach inference.

`embedding_runs` records processing authority, complete contracts, ordered membership, revisions,
coverage, diagnostics, and publication authority. `chunk_embeddings` binds each variable-dimension
pgvector value to its owning run, processing/artifact/chunk evidence, logical identity, and optional
reuse source. Composite foreign keys and checks enforce ownership, hashes, dimensions, unit norm,
and reuse provenance. Publication locks the snapshot and atomically inserts the run and all rows
before moving `active_embedding_run_id`. Failed and superseded attempts cannot replace active
evidence or supply reuse.

Preparation can be interrupted. Each worker batch of at most 32 chunks is written to
`embedding_vector_cache` (migration `0049`), keyed by project, embedding contract and text hash, so
a stopped, failed or timed-out attempt loses at most one batch and the next attempt embeds only what
is missing. A vector depends on nothing else, so it also survives a processing-contract change. The
immutable run is still published whole, in one transaction; nothing is searchable before that. A row
taken from this cache is labelled `cached`, never `reused`, because it names no source row. One
preparation runs at a time and a second is refused. Searches share the model worker with it, wait
for at most the batch in progress, and give up at their own deadline.

The pinned CPU MiniLM adapter embeds `chunk.content` verbatim. Long documents are tokenized without
truncation, split into consecutive token-ID payload windows, encoded in batches, normalized per
window, averaged by non-special-token count, and normalized again. Queries are trimmed only at the
edges and rejected rather than truncated when empty, over 4,096 UTF-8 bytes, or over the model
payload-token limit. PostgreSQL pgvector cosine distance implements exact search, with stable chunk
key and chunk ID as deterministic tie-breakers. Locator-prefix, language, and kind filters are
applied through authoritative joins before ranking and limit. Only ranked chunk IDs are hydrated
with source. Search holds a shared snapshot lock, uses deadline-bounded transaction-local
statement/lock timeouts, and rechecks both authorities before returning.

## Lexical and hybrid retrieval

The common snapshot-scoped `/search` contract requires `exact`, `lexical`, `semantic`, or
`hybrid`. A retrieval application service owns mode orchestration and exact-arithmetic RRF; a typed
retrieval session holds one shared snapshot lock while PostgreSQL selects candidate metadata and
hydrates final IDs. Every branch revalidates current processing authority, structural dependencies,
ownership, quarantine/supersession, filters, and source hashes before returning.

Pointers, flags and revisions are read again on every check, under the shared snapshot lock. The
comparison of a run with its structural dependencies reads every symbol, but both sides are written
once, so its result is remembered per process by run, analysis and dependency contract. Rows edited
by hand in the database are therefore noticed only by a new process.

Two lexical rankings exist. `BUILDLENS_RETRIEVAL_POLICY` selects the default, a search request may
name another in `policy`, and results and evaluation manifests record the one that ran.
`stage8.retrieval.v2` is the default since 2026-12-24; [the evaluation
record](EVALUATION.md#lexical-v2-against-v1-24-december-2026) gives the measurements.

**`stage8.retrieval.v2`** ranks with BM25F, computed in PostgreSQL. `chunk_lexical_documents`
(migration `0048`) holds one `english` text-search document per chunk of an active run, written in
the transaction that publishes the run. The path, qualified symbol name, heading path and JSON path
form the header field with weight 3; the content has weight 1. Both are split at camelCase and at
every non-alphanumeric character, so `getUser`, `get_user` and "get user" are the same words. One
matching word is enough to be a candidate; rare words count more, and long chunks count less
(k1 0.9, b 0.4). Document frequencies cover the whole searched run, before filters. Exact symbol and
path matches still come first. A question of stop words alone has no lexical candidates.

**`stage8.retrieval.v1`** is unchanged and described next. Exact matching is common to both.

Exact matching bypasses normalization and compares declaration name, qualified name, and full
artifact-processing locator using literal case-sensitive `C` collation. Lexical matching applies
`buildlens_lexical_normalize_v1` identically to fields and plain queries, then uses explicit
`pg_catalog.simple` vectors. Content, symbol qualified name, path, and joined heading/JSON metadata
are independent groups: every query term must match within one group. The maximum matching group
rank is reported; exact matches precede lexical scores without receiving a fabricated score.

Migration `0009` adds GIN expression indexes for content, symbol qualified names, and locators.
Heading/JSON metadata stays scoped and unindexed because its array conversion is not immutable.
Each component fetches at most 100 distinct chunk candidates plus one truncation probe. Hybrid
unions the lexical and semantic lists by chunk UUID and computes `1 / (60 + rank)` per present
component. Exact matches sort before fused scores. Candidate queries do not project source bodies
or vectors; only the final at-most-50 IDs are hydrated in one batch.

## Bounded context construction

Stage 9 is a query-time application layer above the shared Stage 8 ranking path. Public search stays
capped at 50 hydrated hits; the internal context entry point uses the same exact, lexical, semantic,
and hybrid implementation and returns at most 100. A separate `ContextService`, `Reranker`,
`RerankerRuntime`, evidence store, and exact `ContextSizer` keep generation, ORM objects, and model
library objects outside domain results.

Candidates are authority-validated, identity-deduplicated, and checked against the current
zero-overlap producer contract before inference. Learned mode admits at most 32 candidates to the
pinned local cross-encoder and ranks finite raw logits descending with retrieval rank, stable key,
and UUID tie-breakers. Retrieval-order mode bypasses the worker entirely. Up to eight selected seeds
may discover only part indexes immediately before or after the same artifact-processing logical unit.
Expansion is one hop, preserves all parent edges, never crosses a missing part, and reapplies the
original filters.

Packing is rank-first, whole-item, and skip-if-does-not-fit: seeds precede neighbours, there is no
truncation or backfill beyond the selected seed set. The current allowance is 16 observations and
32,000 exact UTF-8 bytes for a versioned canonical JSON projection containing the query and complete
citation-bearing evidence. Diagnostic/ranking traces are excluded from that projection and separately
response-bounded. Ask separately counts its full provider request before generation.

Expansion and final hydration use short shared-lock sessions around PostgreSQL reads. No database
lock is held during model loading or inference. Final IDs are rehydrated and compared with the
observations used for construction before return. Context packages, raw reranker scores, and decisions
are not persisted.

The dedicated reranker process loads only the explicitly acquired pinned safetensors/tokenizer from a
verified cache with offline and telemetry-disabled settings. It uses CPU float32, one intra-op and one
inter-op thread, bounded non-overlapping passage windows, batches of eight, an absolute request
deadline, sampled RSS supervision, and terminate/kill/reap replacement after failure. The embedding
and reranking workers can be resident together; each 2 GiB threshold is per-worker, not a total
application memory ceiling.

## Grounded Ask mode

Stage 10 adds a single-turn `AskService` above `ContextService`. The context package is built once
using the caller's existing retrieval and ranking policies. Evidence is assigned request-local `E1`,
`E2`, ... IDs. `ContextService.verify_result` rechecks publication authority and exact stored chunks
before token counting, before generation, and after generation. PostgreSQL sessions do not span
provider calls. Empty evidence produces a deterministic `insufficient_evidence` result without
cloud traffic.

The selected Gemini adapter uses the official Google GenAI Python SDK with `gemini-3.8-flash`,
Gemini `count_tokens`, structured JSON output, and the same server-owned prompt and validation.
The identical contents supplied to counting and generation include the instructions, question,
evidence, and schema text. The Gemini Developer API token counter cannot accept generation config;
the output schema is also supplied as a structured-output generation setting. The retained OpenAI
Responses adapter is selected with `BUILDLENS_GENERATION_PROVIDER=openai` and uses `gpt-6-luna`,
strict JSON schema, server-owned prompt
instructions, no tools, no history, no streaming, zero SDK retries, `store=false`, and disabled
truncation. The provider counts the full model-visible request including the output schema. The
product input ceiling is 30,720 tokens after reserving 2,048 output tokens. If the Stage 9 package
does not fit, ContextService repacks only its existing whole items, retaining seed support and
original evidence IDs. The response is accepted only after strict JSON and citation-membership
validation. Source locations and excerpts come from authoritative records, never model text.

Ask is disabled by default. `BUILDLENS_GENERATION_PROVIDER` selects exactly one provider with no
fallback. The backend alone holds the selected provider's API key. `GET /generation` reports the
selected provider and model and inspects local configuration without contacting either provider.
No Ask database tables, stored conversations, prompt logs,
or answer caches are added. The UI invalidates pending results on question, policy, filter, snapshot,
or evidence-operation changes, and rechecks authority before rendering a completed answer. Browser
cancellation does not guarantee cancellation of provider processing or billing.

Schema and citation validation establish structure and membership; they do not prove statement
faithfulness. The synthetic Gemini real-provider and local reranker closure gates passed; their
execution evidence and limits are recorded in CURRENT_STATE.md. The OpenAI paid gate remains unrun.

## Security and resources

The API is a local interface bound to loopback and is unauthenticated by default. Host/origin
restrictions and JSON mutation guards protect browser entry points; they are not an authentication
system. `BUILDLENS_API_PAIRING_REQUIRED` opts in to requiring the operator credential or a paired
session on every route; see [SECURITY_MODEL.md](SECURITY_MODEL.md) for the boundary and its limits.
PostgreSQL
Compose exposure is loopback-only and credentials must come from environment configuration.

Inventory, ignore controls, fingerprints, and processing use descriptor-relative no-follow
traversal and carry root device/inode identity. Final files are opened nonblocking before their
regular-file check. Symlinks, mount crossings, missing/unreadable files, observable substitutions,
and read failures produce source-free diagnostic codes. A parent deadline bounds potentially
blocking filesystem operations, processing, and worker communication.

Git invocation disables system/global configuration, executable fsmonitor and ordinary hooks,
configured content filters, and optional index writes. Duration and output are bounded; timeout
terminates its process group. Ignore controls outside the registered root fail closed.

Processing defaults are 1 MiB input per artifact, 64 MiB consumed bytes per operation, 5,000
eligible candidates, 4,096 characters per chunk, 1,024 chunks per artifact, and 20,000 chunks per
run. Excluded entries remain visible without consuming eligible-candidate slots. Failed reads count
actual consumed bytes. An artifact exceeding its chunk budget loses its whole partial output;
already completed artifacts can form a partial run. Positive, consistent configuration is required.

Embedding defaults are 20,000 chunks, 64 MiB source input, 128-row content pages, 16 inference
windows per model batch, 32 windows per chunk, 100,000 windows per preparation, and 64 MiB retained
vectors plus serialized provenance. One lock admits either preparation or search. Model load,
inference inactivity, preparation, and search deadlines are supervised. Worker RSS is sampled
against a configurable 2 GiB threshold; this is not an instantaneous operating-system memory cap.

Both extraction and chunking apply the same high-confidence secret screen before persistence.
Matching artifacts are rejected entirely; matching text is not logged or included in diagnostics.
The screen is deliberately narrow, not comprehensive secret detection. Permitted expression
fragments and chunks are sensitive source content stored in PostgreSQL.

## Queries and browser state

Status and history use summary projections; paginated lists use database counts and batched
queries. Chunk lists omit content, and symbol lists omit expression text. Only scoped detail
endpoints retrieve source. Default content access requires compatible active evidence (fresh for
processing). Explicit history can expose compatible retained content with run/freshness metadata.
Quarantined content is inaccessible through both normal and historical endpoints.

Missing parents/explicit run IDs return 404; unavailable current evidence and conflicts return 409;
infrastructure failures return sanitized 503 responses. The API never claims persistence after a
failed database operation. Responses carry structured error codes and relevant locators/provenance.

Frontend state is scoped to project, snapshot, evidence revision, mode, query, and filters. Scope
changes clear selected content; requests are aborted or late responses ignored. Structural and processing refreshes are
coordinated. Outcomes, symbols, imports, changes, chunks, and run history are paginated with server
totals. Semantic results are additionally scoped to the current run, query, filters, and newer searches.
Latest attempts, usable evidence, stale evidence, and quarantine have distinct displays.

## Retention and scope

There is no automatic history deletion. Operational diagnostics expose retained row counts,
stored chunk bytes, expression storage, and pending constraint validation. Real upgrades require a
verified backup; repair validation uses generated disposable databases and actual migrations.
Snapshots are observations, not content archives. If old bytes no longer exist and no compatible
evidence can be reused, create a new snapshot; never relabel current bytes as historical input.

Stage 10 deliberately adds no ANN index, fuzzy redundancy,
query rewriting, GraphRAG, agents, import resolution, call graphs, authentication, automatic
scanning, automatic regeneration, or durable context traces. See `CURRENT_STATE.md` for actual
verification evidence and remaining limitations.


## Stage 11 native evaluation

The CLI evaluation adapter composes the existing `RetrievalService`, `ContextService`, and
`AskService` through `infrastructure.runtime`. HTTP dependencies use the same constructors and
worker lifecycle. Application evaluation, binding and metrics modules depend on domain contracts
and ports, without FastAPI or SQLAlchemy. PostgreSQL evidence inspection and atomic local JSON/
Markdown persistence remain infrastructure adapters. No routes, tables, migrations or frontend
features were added.

The shared eligibility policy excludes `.buildlens-eval` with reason `evaluation_data`; the policy
is versioned `stage2.v3` and source reader `posix-secure-reader.v3`. Inventory pruning, processing
and direct source reads enforce the same rule. The inventory reader has an explicit exact-path
control read for `.git/info/exclude` that preserves existing ignore evaluation while leaving VCS
metadata and benchmark files excluded from source access.

`ContextResult.ranking_observation` contains bounded identities, coordinates, hashes, retrieval
component ranks/scores, exclusions, actual pre-seed selection order and reranker windows, without
vectors or duplicated source bodies. It is constructed from existing decisions and is excluded
from equality, repr, HTTP serialization, diagnostic admission, sizing, prompt projection, token
counts and request digests. Production never reads the record. A one-way, invocation-local
ContextVar collector retains completed stages for evaluation, including failures. It follows Ask's
`asyncio.to_thread`; collectors perform no IO or inference, and collector exceptions are swallowed.
An unavailable observation withholds dependent metrics without changing production success.

Stage 8 retrieval, pre-seed ranking, packed Stage 9 context and final Ask generation evidence are
separate observations. Only pre-seed ranking drives the three-way ranking comparison. Expanded
neighbours contribute to delivery coverage. Ground truth binds exact decoded Unicode half-open
source spans, fingerprinted artifacts and portable reviewed chunk selectors to retained frozen
processing output. Gap-free union coverage is permitted within the same bound artifact; filtering,
changes and ambiguity invalidate bindings rather than becoming retrieval misses. Corpus preflight
checks native ownership, freshness, compatibility, complete membership and exclusion provenance
through existing PostgreSQL gates. Mid-run authority changes invalidate comparison.

Local runs retain versioned dataset/corpus copies, implementation and lockfile digests (including
uncommitted/untracked source), explicit settings, execution order, sanitized errors, native evidence
and atomic per-case artifacts. Offline reports validate retained digests and support rescoring both
sides with a reviewed judgment revision. Human facet, statement and citation-link reviews are tied
to result digests; structural checks never imply semantic entailment. Requested/sent/unknown-effective
provider metadata is observed from existing adapter request construction; provider-reported fields
are recorded separately, without changing arguments or assuming defaults.

**Stage 11 is closed with an inconclusive/partial provider benchmark; answer quality is not
passed.** Infrastructure verification **passed** the migrated PostgreSQL integration,
full backend/static/frontend regression checks and pinned real local-model checks. A compatible
retained corpus contains 2,099 chunks from 157 searchable artifacts; its partial processing and
unsupported-language limits are explicit. All 30 reviewed cases bind and the real three-way retrieval
run completed 90/90 calls without errors or authority changes. At packed context, complete approved
evidence was delivered for 5/24 semantic, 5/24 hybrid and 7/24 reranked answerable cases. Lexical
returned no candidates for all 30 full-sentence queries, so semantic/hybrid orders were identical.
Source-span coverage and binary relevance are separate measurements, neither proving semantic
answer quality. Dataset revision `4-r1-reviewed` records the user's explicit R1 acceptance of
30 definitions and 798 judgments (98 relevant, 700 irrelevant). Offline rescoring of unchanged
native observations gives MRR@32 0.4560 / 0.4560 / 0.5972, Recall@5 20.64% / 20.64% / 42.94%,
and Precision@5 15.00% / 15.00% / 33.33% over the 24 answerable cases.

Human ground-truth approval is **approved** for the reported cutoffs 1/5/10/32 and MRR@32:
every returned answerable cutoff position is judged, and 30 known relevant sources outside rank
32 remain in Recall denominators. The reference set is curated, not exhaustive corpus relevance.
Deeper unjudged positions keep native whole-list provisional flags. The original draft and
proposal packet remain preserved; approval provenance and definition/judgment digests are separate
revision artifacts. Repeated rescoring is byte-identical, all 90 case files are unchanged, and
offline self-comparison passed. The human then explicitly authorized the exact R1 sharing scope
and 90 existing production Ask evaluations. The retained Gemini corpus run completed 90/90
invocations with stable authority and successful counts (270), but provider verification is
**inconclusive/partial**: 2 valid hybrid abstentions, 69 rate-limit failures and 19 generation-unavailable
failures; zero answered responses. No retries or fallback were used. All generation evidence
stayed within the authorized frozen packages, and observed retrieval/ranking matched the earlier
baseline. Failed-generation usage and underlying unavailable causes remain unknown.

The human explicitly **approved A1**, finalizing the six task-correctness, facet and abstention
judgments for both valid responses. Each is an appropriate safe abstention against supplied
incomplete evidence, incorrect for completing its answerable task, with the sole required
facet missing. All eligible responses are reviewed (2/2); 88 operational failures have no
answer and are ineligible. Zero statements/citations leave grounding, citation precision and
completeness, and direct/inference support N/A with zero denominators. No LLM judge or invented
reviewer identity was used. A complete three-way answer-quality comparison is unavailable;
answer quality is **not passed**.

The compact expected-answer summary was corrected to the already approved frozen locator
`backend/src/buildlens/domain/source.py` for `processing_contract()`. Definitions, bindings
and semantic judgments were unchanged. Actual approval and reviewed files are separate from
sealed as-presented proposals and original execution-time manifests. Native rescoring validates
the reviews against exact result digests; final closure records reconcile its generic
`partial: 2 result reviews` label with 2/2 eligible coverage and 88 ineligible failures.
Three small finalization tests and native review/zero-denominator/score-integrity checks passed;
repeat scoring was byte-identical, and all 180 case files plus manifests, approved dataset,
authorized scope and retrieval scores stayed unchanged. No new provider request or full gate
was run. Stage 11 closure records retain partial/inconclusive provider verification separately
from passed infrastructure and approved retrieval/human-review states. That Stage 11 closure
made no Stage 12 or production retrieval/reranking policy change; Stage 12 subsequently
completed as documented below. See [evaluation workflow and actual
measurements](EVALUATION.md) and `CURRENT_STATE.md` for retained identities, results and limitations.


## Stage 12 framework laboratory

**Status: complete, 2026-10-25.** The implementation, recorded benchmark and verification,
including final targeted corrections, are complete with the limitations and review history
in [CURRENT_STATE.md](../CURRENT_STATE.md). Real lab generation remains unimplemented;
completion does not imply a new independent review or hosted-CI run.

The laboratory is a separate bounded context; no production table, migration or Stage 5–11
behaviour changed. `domain/lab.py` holds framework-free contracts (strict experiment schemas,
canonical digests, pipeline catalogue, LabItem/LabStep, shared packing, anchoring);
`application/lab.py` and `application/lab_evaluation.py` orchestrate builds, queries and tiered
scoring through ports. **Framework code runs only in supervised worker processes**
(`infrastructure/lab/workers/{langchain,llamaindex}`, plus an isolated `langchain-postgres`
environment under `backend/lab_envs/`). An architecture test asserts no module outside the worker
packages imports a framework, and the API process never loads one.

```text
API / CLI process ── LabService ──► Corpus Gateway (authoritative chunks, verified vectors,
      │                               secure-reader artifacts with fingerprints + screen)
      │                         └──► NativePipeline (unchanged ContextService + observation hooks)
      │  stage12.worker.v1 (bounded frames, deadlines, callback allow-list + budget)
      ├──► LangChain worker   ─┐  callbacks: embed, rerank, native candidates, neighbours,
      ├──► LlamaIndex worker  ─┼─ read-only tools ──► CapabilityBridge (BuildLens locks,
      └──► langchain-postgres ─┘                     contracts, budgets, authority)
```

Workers receive a scrubbed environment (no production database URL or provider key; only the
database-scoped workers that serve LS-1/2/3 receive the separate lab database URL), private
HOME/TMPDIR and an audit-hook guard (network, process creation, writes, renames/links on both
paths, protected reads and listings, absolute-path-only opens because the `open` event omits
`dir_fd`, no symlink creation). Any failed request kills and replaces the worker. This is process
isolation plus defense in depth, **not** an OS sandbox: C extensions and ctypes bypass audit
hooks. The parent re-verifies every returned item against authoritative evidence, and accepts
precomputed-vector reuse only when zero document texts were embedded and the framework's own
persisted vectors match the stored digests. pgvector experiments use a separate server and
least-privilege role. Lab state lives under the already-excluded `.buildlens-eval/lab/`, so the
`stage2.v3` policy and the frozen Stage 11 corpus binding are unchanged. Design and measured
findings: [FRAMEWORK_LAB.md](FRAMEWORK_LAB.md).


## Stage 13 — Semantic Project Model

**Status: Milestones A–D implemented (migrations 0010–0013); the real-model quality evaluation is
deferred, not passed.** Design, deviations and verification: [SEMANTIC_MODEL.md](SEMANTIC_MODEL.md).

**Multi-language structure (Milestone A)**

**Producers**
- Structural runs keep the frozen Python declaration producer. The run-level `producer_contract` still means *the Python declaration producer only*.
- Additive per-artifact passes are recorded in `artifact_extractions`, each with its own contract digest:
  - `python-facts.v1`, a second `ast` + `tokenize` pass beside the unchanged parser
  - `typescript-declarations.v1` and `javascript-declarations.v1`, parse-only `tree-sitter` in the same supervised worker, with a canary handshake and fail-closed grammar checks
  - `syntax-<language>.v1` for Go, Rust, Java, C, C++, C#, Ruby, PHP, SQL and Shell: declaration names, containment and spans from a tree-sitter grammar, and nothing else. No imports, references or resolution are claimed (`infrastructure/structural/syntax_only.py`)
- `domain/extractors.py` is the language registry; `tier` separates resolved from `syntax_only` languages.

**Incremental evidence and coverage (migration `0052`)**
- Reuse and identity continuity look for the nearest verified evidence of the same artifact in the project, so an un-analysed snapshot does not break either. Continuity depends on the identity scheme, not on the reader or Python patch version (`declaration-continuity.v2`).
- Unchanged files are exempt from the operation deadline and byte budget. When a limit still drops a file that had evidence, the run is stored but not activated (`withheld_limit_loss`); repeat it to continue, or pass `accept_coverage_loss=true`.
- `structural_analyses.coverage` counts syntax-only, unsupported, generated, partially parsed and limited files (`domain/structural.py` documents the keys). A run with unsupported source files is `partial`, never `complete`.

**Authority**
- A parsed non-Python artifact must reference its declaration extraction (DB CHECK).
- It is current only while that contract is current (M4). Python evidence in the same run is unaffected.

**Processing**
- `processor_route` (`application/processors.py`) names the processor for every file. Declaration languages need verified structure; `syntax_only` chunks follow grammar declarations; `text_only` chunks are plain text of a recognised format without symbols; lockfiles and generated files have no route.
- Chunks are cut from offset-precise declaration regions.
- `artifact_processings.fingerprint_scheme` tags TS/JS dependencies (`ts-declarations-dependency.v1`); `NULL` remains the legacy Python fingerprint.
- A TS extractor contract change makes processing runs that contain TS dependencies stale, because Stage 5 freshness is run-level. Runs without TS dependencies are unaffected.

**Migration and limits**
- Migration `0010` is additive, and its downgrade refuses while Stage 13 evidence exists.
- Nothing is executed or resolved: no Node, no tsconfig, no module resolution in production.
- AI interpretations are a separate record (controlled generation, below).

**Semantic catalog (Milestone B)**
- `application/semantic_catalog.py` builds a snapshot-owned, immutable catalog run as a pure function of persisted rows: the active structural run, the active fresh processing run's chunks, and the inventory. No source reader is called on this path.
- `application/fact_renderer.py` renders every `F#` fact from its cited rows. Read-time detail re-loads those rows with the same normalisers and compares digests.
- `application/recognizers.py` holds the six labelled recognizers.
- `infrastructure/persistence/semantic.py` publishes under the snapshot lock with captured authority and a `superseded` flag; failures are retained.
- Migration `0011` adds the four catalog tables and `project_versions.active_semantic_catalog_run_id`. Its downgrade refuses while catalog runs exist.
- A catalog is stale when its captured structural or processing authority changes, processing freshness fails, or the catalog contract changes. Current reads then return 409; explicit history stays readable.
- The `/explore` UI and the snapshot panel's "Semantic catalog" section sit over `api/semantic_routes.py`.

**Controlled generation (Milestone C)**
- `application/semantic_generation.py` owns plans, the T0–T4 lifecycle, reuse and read-time entry state; `infrastructure/persistence/semantic_generation.py` does all coordination with rows, row locks and `clock_timestamp()` (no job platform).
- `application/outbound_gate.py` is the only path to provider traffic: single-use tickets minted in T1 and redeemed against the exact canonical bytes.
- `application/semantic_prompt.py` rebuilds and integrity-checks packages; `application/semantic_validation.py` validates claims deterministically.
- Adapters live in `infrastructure/generation/semantic_{local,openai,gemini}.py`; the Ask adapters are unchanged.
- Migration `0012` adds plans, runs, attempts, outcomes, late receipts, interpretations, claims, index entries, the active index pointer and `semantic_entities.content_digest`.

**Evaluation and hardening (Milestone D)**
- `application/semantic_metrics.py` reports grounding metrics and hard gates H1/H2; `application/semantic_review.py` holds the v2 pre-registration (rubric and denominators bound to code), a catalog-frozen stratified sample with a disjoint pilot, outcome classification without replacement, digest-bound packets, scoring with operational, quality and gate sections kept separate, and recognizer ground truth.
- Plans carry `max_consecutive_provider_failures`: persistent rate limits or outages stop a run (`PROVIDER_FAILURES`); there is no model fallback. Failed attempts record their HTTP status and exception class names only, never provider messages or bodies.
- The validator rejects bidi controls; Explore renders them visibly; mixed-script identifiers are a catalog limitation.
- Review integrity: packets are bound to the sample's snapshot and catalog and to the pre-registered provider and model. Scores recompute the hard gates within the sample's scope and report an overall `passed`, `failed` or `inconclusive`. Migration `0013` adds the `configuration_invalid` attempt outcome.

## Stage 14 — Architecture Intelligence

**Status: Milestones A–D implemented (migrations 0014–0016).** Design, contracts, evaluation and
deviations: [ARCHITECTURE_INTELLIGENCE.md](ARCHITECTURE_INTELLIGENCE.md).

**Module graph (Milestone A)**
- **Builder:** `application/architecture_builder.py` builds a snapshot-owned, immutable architecture run as a pure function of persisted rows: the captured catalog run, the import and export rows it cites, and the inventory. No source reader is called.
- **Graph algorithms:** `domain/architecture_graph.py` (iterative Tarjan, condensation, bounded BFS, witness paths). There is no graph database or networkx.
- **Integrity (`architecture-integrity.v1`):**
  - every node, edge, component and diagnostic stores a digest over all its semantic fields and its evidence-link set;
  - links, members and subjects are rows with same-run composite FKs;
  - authoritative reads re-verify every asserted element and its evidence, and fail closed with 409;
  - `/integrity` is the non-authoritative full inspection.
- **Cache:** a per-process cache holds topology only. Each request re-checks freshness and the per-table fingerprints first (I-C1…I-C5).
- **Migration:** `0014`.

**Literal evidence and API (Milestone B)**
- **Literal passes:** additive extractor passes (`python-architecture-literals.v1`, `ts-architecture-literals.v1`) run in the supervised worker. They are never part of the catalog contract or processing fingerprints, and failures are confined to the pass.
- **Literal rows:** sanitised to scheme, host, port and path before persistence, with caps of 256 rows per artifact and 50,000 per run. Migration `0015`.
- **API projection:** `application/architecture_api.py` covers router binding and mount chains, request sites from recognised sinks and qualified wrappers only, folding, and `api-matching.v3` candidates.

**Views and rules (Milestone C)**
- **Views:** `application/architecture_views.py` builds manifests, packages, the database view, frontend routes, layer candidates and functional slice candidates.
- **Rules:** `application/architecture_rules.py` handles owner-declared intent: append-only rule sets (migration `0016`), with conformance evaluated per request.

**Evaluation and hardening (Milestone D)**
- **Evaluation:** `application/architecture_evaluation.py` (`architecture-evaluation.v1`) holds the pre-registration guard, mechanical scorers, module-unit export, the blind API packet with sealed answers, and the sink-recall sample.
- **Oracle:** `backend/scripts/architecture_differential.{py,mjs}` is the lab-only differential oracle. It is independent of BuildLens and executes nothing from the corpus.
- **Hardening:**
  - typed converters in matching;
  - one layer candidate per scope;
  - direction diagnostics;
  - a containment-only tree root;
  - Stage 13 `verify_facts` now also compares the stored fact text, and loads authority rows in bulk.


## Stage 15 — Flow Tracing (in progress)

**Status:** Milestone A is committed on a local branch. Milestone B (the flow model) is committed on the local branch; Milestone C (the `FlowTrace` engine) is committed on the local branch. Details: [FLOW_TRACING.md](FLOW_TRACING.md).

- **The only Stage 15 source read.** `application/flow_evidence.py` runs an explicit flow evidence run bound to the active structural analysis. The supervised worker gains the ops `flow` and `flow_versions`; existing ops are unchanged.
- **What it extracts.** `infrastructure/structural/python_flow.py` and `typescript_flow.py` lower each scope into a `flow-cfg.v1` statement-level CFG (`domain/flow_cfg.py`) and record callsites, bindings, JSX bindings and summaries as analysis-safe shapes. Display text is stored separately.
- **Persistence.** `infrastructure/persistence/flow_evidence.py` publishes under the snapshot lock and writes only Stage 15 tables plus `project_versions.active_flow_evidence_run_id` (migration `0017`). No Stage 3–14 contract, pointer or freshness rule changes.
- **Flow model (Milestone B).**
  - `application/flow.py` builds a flow model run from one flow evidence run, catalog run and architecture run over the same structural analysis. It reads PostgreSQL only.
  - The pure builder lives in `flow_builder.py`, `flow_python.py`, `flow_typescript.py` and `flow_inputs.py`. It emits nodes and edges in four families (resolution, invocation, effect, response), each carrying a tier, rule, conditions and cited evidence.
  - `infrastructure/persistence/flow.py` publishes them, checking the captured authority, to `flow_*` tables plus `project_versions.active_flow_run_id` (migration `0018`).
  - Reads re-verify the returned elements, their evidence and every cited row.
  - HTTP hops reuse Stage 14 `calls_endpoint` branches unchanged and stay `inferred` with `HTTP_LINK_INDEPENDENT_EVALUATION_PENDING`.
- **FlowTraces (Milestone C).**
  - `application/flow_trace.py` walks a verified run forward or backward from an `entry_point`, with bounds, lanes and layers.
  - Each step keeps four verdicts apart: resolution, CFG reachability, the control-dependence path condition, and feasibility in a sound fragment (`domain/flow_trace.py`).
  - `application/flow_trace_service.py` re-verifies every returned element against PostgreSQL, keeps a per-run graph cache, pins traces in `flow_trace_records` (D4), and proposes natural-language entry candidates through `RetrievalService`. The user chooses.
- **The `/flows` UI (Milestone D).** `frontend/src/components/flows/` renders verified traces read-only:
  - an entry panel, with natural-language candidates shown as candidates only;
  - an outline with four separate verdicts per step;
  - a lane diagram over `layered()`;
  - response and branch panels;
  - a step inspector with stored source.
  State lives in URL parameters, and requests go through the same stale-safe `useRequest`/`useLatestRequest` hooks.
- **References.** `domain/flow_references.py` projects the flow graph into `flow_symbol_references` (migration `0050`): who uses a symbol, with tier, conditions and witness edges. `application/flow_references.py` serves it with the reasons a use could be missing. It is not a second call graph.
- **Explanations (Milestone E).** `application/flow_explanation.py` explains a pinned trace through the unchanged Stage 13 outbound gate and generators: plan → confirm → one ticketed request. The model selects facts by id, `flow-validator.v2` checks each against the trace, and BuildLens writes the sentences. Explanations live in `flow_explanation_*` tables (migration `0019`), never write the flow model and are never Ask evidence.

## Stages 17–18 — Engineering Planning and Native Tools

The provider-independent dispatcher admits versioned snapshot reads, analytical observations, and distinct live Git observations. Native services own evidence authority and verification. The planning application consumes those observations through the registered contracts and publishes bounded immutable `plan.v1` revisions. Its versioned deterministic obligation pass and typed sequencing checks run independently of model suggestions. Scoped analytical queries use existing directional relationships and verification paths. Local preparation, exact outbound authorization, confirmed Stage 16 analysis, and revision approval each have separate lifecycle states. See [Engineering Planning](ENGINEERING_PLANNING.md).


## Stages 19 and 20 Investigator

Implementation and local verification are complete, with founder acceptance recorded on
2026-12-06 for the delivered scope. Independent re-review, transformation sealing and the
separately authorized live-provider evaluation remain open.

The request-driven Investigator shares the native dispatcher and disclosure boundary with Plan.
`domain/investigation.py` defines the versioned contracts; `application/investigations.py` owns
slices, exact previews, model admission, replay and handoff. `investigation_agenda.py` owns
normalized probes and native assessments, independently of model interpretations.

Migration `0023_investigations` adds runs, ordered events, previews, project leases, policy
decisions, physical-return diagnostics and scoped keyset/proof indexes. PostgreSQL time and
monotone fences protect publication. A shared ledger survives checkpoints and conservatively
charges interrupted reservations. The API and loopback-only CLI use one server worker pool.
The `/investigate` workspace requests slices while open and pauses for each exact model approval.

See [Investigator](INVESTIGATIONS.md) and the [implementation report](STAGES19_20_IMPLEMENTATION_REPORT.md)
for the bounded native subset, retention, verification evidence and recorded acceptance.

## Milestone C production orchestration foundation (partial)

The local FastAPI lifespan owns bounded `AgentRuntime` invocations. LangGraph runs in process;
its dedicated PostgreSQL saver schema uses a separate role and session driver lock. Native
workflow records map project ownership to internal opaque thread IDs. Native services retain
all effect, grant, verification and checkout authority. Graph checkpoints contain bounded typed
references and cannot issue grants. Direct native endpoints remain available.

The source investigation and native Verify adapters are implemented; the verification-driven
repair loop and adaptive browser runtime remain outstanding. Browser execution is disabled.
See [the code walkthrough](RUNTIME_OPERATOR_GUIDE.md) and
[implementation status](MILESTONE_C_IMPLEMENTATION.md) for exact boundaries and checked evidence.
