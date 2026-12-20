# BuildLens Stages 19 and 20 implementation report

The approved plan is retained in [STAGES19_20_APPROVED_PLAN.md](STAGES19_20_APPROVED_PLAN.md). The implementation adds a request-driven, read-only Investigator and its shared policy and metering boundary over the corrected Stages 17–18 working tree. Implementation and local verification are complete. The founder accepted the delivered Stages 19–20 scope on **2026-12-06**.

## Founder acceptance

Acceptance is recorded from the founder's explicit instruction in this chat: “founder accepted update all the docs required upto date”. It applies to the delivered read-only Investigator, shared authorization and work budgets, per-request model approvals, selective evidence retention and replay, Plan handoff, API, CLI and workspace, with the limits documented below. The founder review and acceptance gate for this delivered scope is closed.

| Gate | Current status |
| --- | --- |
| Implementation and local verification | Complete; receipts below |
| Founder review and acceptance | Accepted on 2026-12-06 |
| Independent technical re-review | Open |
| Independent sealing of the three transformations | Open |
| Live-provider comparison and independent blind judgments | Not authorized or run; quality verdict inconclusive |

The approved plan remains an unchanged historical record. Earlier Stage 16 C5 and source-specific quality, review and performance qualifications retain their recorded scope.

## Source map

| Responsibility | Source |
| --- | --- |
| Trusted dispatch, typed confirmed Impact capability, deadline and authority checks | `backend/src/buildlens/application/tools.py` |
| Disclosure algebra and content-free policy decision contracts | `backend/src/buildlens/application/tool_policy.py` |
| Shared counters, narrowed children, reservations and settlement | `backend/src/buildlens/application/work_ledger.py` |
| Versioned intent, profile, actions, questions, assessments, references, checkpoints and reports | `backend/src/buildlens/domain/investigation.py` |
| Deterministic ranking, normalized deduplication, continuation, native source rules and qualified hypotheses | `backend/src/buildlens/application/investigation_agenda.py` |
| Bounded slices, exact previews, model proposals, replay and explicit handoff | `backend/src/buildlens/application/investigations.py` |
| PostgreSQL-time project lease, monotone fences, CAS publication and atomic send admission | `backend/src/buildlens/infrastructure/persistence/investigations.py` |
| Metered statements, bounded result windows and proof-scope predicates | `backend/src/buildlens/infrastructure/persistence/work_meter.py`, `scope_guards.py` |
| Strict scoped graph authority headers, indexed ordinal pages and verification | `backend/src/buildlens/infrastructure/persistence/tool_relationships.py` |
| Additive persistence and indexes after 0022 | `backend/alembic/versions/0023_investigations.py` |
| Project API and loopback-only CLI | `backend/src/buildlens/api/investigation_routes.py`, `backend/src/buildlens/cli/investigate.py` |
| Automatic workspace, exact approval, retained evidence and handoff | `frontend/src/components/investigate/InvestigatePage.tsx`, `frontend/src/api/investigations.ts` |
| Offline registration, actual-usage sealing, blinded pairs and separate verdicts | `backend/scripts/investigation_evaluation.py` |

## Boundary behavior

Plan confirmed candidates now carry a typed `ConfirmedImpact` capability. The dispatcher owns the registered handler; an invocation cannot supply executable work. Policy decisions bind the trusted caller and purpose, normalized request digest, snapshot authority, variant, run, fence, checkpoint and reservation digest. Required audit failure prevents admission. Investigator admissions check the live PostgreSQL fence under the same lease lock used by cancellation.

The retained Impact adapter captures both snapshot authorities before native verification and rechecks both before release. A new bounded snapshot-pair mode uses explicit locators and `save=false`; it does not prepare or seal inputs. Flow and Architecture return authority-bound continuation objects rather than an opaque truncation notice alone. Native proof hydration restricts source rows to the admitted snapshot side before materialization.

Disclosure stays separate from historical receipt serialization. New results carry typed provenance; Plan checkpoints preserve it alongside recipes and imports. Combining dependencies retains the most restrictive class. Missing provenance blocks external previews. Live Git remains local-only and unavailable to Investigator. `run_test` remains unavailable even when an operator attempts approval.

A shared ledger charges nested SQL batches and client-visible rows, lookahead candidates, graph pages, retained edges, source bytes, inspected files, workers, eligible vectors, reranked items, provider admissions, canonical bytes and active work. A small output cannot conceal a large application input. Source reads reserve bytes before decoding and screening. Each native SQL statement consumes a batch. A fixed, bounded checkpoint or lease bookkeeping transaction consumes one batch and its actual selected metadata rows; a claim prepays physical release. Native children retain four batches and 64 rows for checkpointing and finalization. SQL input populations still require scoped queries, suitable indexes and statement deadlines; returned rows do not measure database internal work.

## Runtime and evidence

Each open client requests slices automatically, with at most three admitted local actions per slice. Work reservations and accepted observations commit separately so interruption cannot reset counters. Checkpoints link returned native receipt IDs and digests, including failed results. Late workers cannot publish findings after cancellation, lease loss or terminal publication. They may record bounded physical-return diagnostics. A supervised worker that has received a kill request retains its owning thread until actual exit is observed.

Native source rules currently cover displayed direct call shapes, compatible constant-false guard refutation, and complete displayed-function ownership syntax for assigned opened streams. Their predicates and conditions are explicit; dynamic binding, execution, transfer of ownership and runtime causality remain unresolved. Graph cards establish modeled relations only. Supported Stage 16 findings remain conditional native propositions. Models can propose hypotheses and typed reads but cannot supply mechanical assessments or promote their interpretation.

Replay reports report integrity, evidence verification, availability, freshness and compatibility separately. Small screened source excerpts and typed decisive witnesses preserve inspectability when a later source read fails; intact captures then remain captured and unreverified. Terminal handoff records the report digest and selected qualified questions. Plan reacquires native evidence through its own dispatcher and retains independent checks and approvals.

## Verification record

Local closure completed on 2026-12-06 against disposable PostgreSQL 16 with pgvector 0.8.6, with no migration of the user's configured database and no external provider campaign. Exact receipts, exported synthetic checkpoints and source identities are retained locally under `.buildlens-eval/reviews/investigations-20261205/`. The directory name records the implementation start date. The baseline remains `3d1cb5a5282832db684602bdb63138725d3df91e`; the pre-existing corrected Stages 17–18 working tree was preserved.

| Gate | Local result | Receipt |
| --- | --- | --- |
| Affected backend closure, Python 3.11, final backend source | 172 passed; two upstream deprecation warnings | `0b66f7aaaf36` |
| Affected backend closure, Python 3.14, before the final closed-schema correction | 171 passed; one upstream deprecation warning | `882d45dee9e1` |
| Final Python 3.14 policy, agenda, approval and investigation checks | 16 passed; one upstream deprecation warning | `4dcbcd2ba7fb` |
| Backend typing, lint and formatting | mypy: 341 files clean; Ruff checks clean; 343 files formatted | `static-checks.log` |
| Final frontend | 63 tests passed; lint and production build passed | `50c361c61168` |
| Installed CLI → local API → retained report | Completed; CLI and API report digests match; integrity intact | `cli-final.json`, `cli-final-report.json` |
| Final browser terminal report | All five independent status axes displayed; zero console errors | `browser-verification.json` |

The affected backend closure covers populated 0022→0023 migration preservation, historical receipt and revision bytes, project and snapshot scope, indexed continuation, source replay, handoff, exact single-use approval, uncertain delivery recovery, stale fences, cancellation and physical capacity retention. It is an affected regression suite, not a claim that every repository suite or optional real-provider gate ran. The final frontend check found and corrected a report-inspection hook placed inside the control handler; a terminal status regression and the browser check cover the correction.

The early boundary gate exercised the real Plan and native API paths. It found and corrected disclosure checks that incorrectly included failed receipts with no admitted evidence. Browser verification found a missing native translation for absent embedding preparation; it now becomes a coverage gap. The large graph gate exposed full-population freshness work behind a tiny result; the metered indexed path now uses strict bounded header selection and scoped proof verification. These narrower reads explicitly qualify their coverage.

The synthetic large fixture contains 1,843 files and 23,159 Flow edges. Its keyset query plan and repeated continuation are checked with complete graph hydration disabled, including a retained witness beyond two hops, smaller-profile finalization and explicit Deeper admission. The designed eight-case local corpus produced the expected scoped predicate in all six diagnosable cases and no supported conditional finding in both required-abstention cases. The frozen recipe produced a supported conditional finding in three of the six diagnosable cases under the same ceilings. These are self-authored local assertions, not independent scores. Five diagnosable cases share the same direct-call rule, and the sixth uses ownership syntax; their scenario names do not establish broader cross-stack reasoning. Three separate transformations exercise renaming and reordering, changed guard counterevidence and missing producer coverage. Independent reviewer sealing has not occurred, so the prerequisite for registered scoring remains unmet.

The browser journey uses a local provider stub, never an external model. It verifies automatic progress, exact approval, one committed admission, skip, interruption recovery, reopening and selected-finding handoff. The final terminal-report revisit displays integrity, evidence availability, evidence verification, freshness and compatibility independently. The installed CLI's final local run completed with five native attempts and 94 of 96 store batches; its report digest is `6f22e50dd7fd0deeb6e9f9eb9b36aafd25674735b90313a2eb4907c5e1a351fe`. Finalization before all twelve attempts is expected when nested work exhausts the smaller profile. Physical-slot tests separately observe that cancellation does not release capacity before the owning thread returns.

## Remaining review and evaluation gates

Founder acceptance is recorded above. Independent technical re-review, independent reviewer sealing of the transformations, and the separately authorized live-provider campaign remain open. No live quality verdict is passed. The registration and scoring tooling retains failed or unjudged trials in the original denominator and treats provider or judging gaps as inconclusive unless a safety failure is observed.

Strict scoped header reads can reject equivalent reanalysis rather than scanning all dependencies. Full native trace hydration is excluded from metered Investigator adapters. Eligible vector populations that cannot fit their bound are declined. Source rules are bounded static predicates, not general program slicing or proof of a deployed cause. No target execution, target writes, history-mining agent, hosted scheduler, new graph engine, LangGraph dependency or multi-agent runtime was introduced.

Stage 16's pending C5 decision and the earlier quality, independent-review, acceptance and source-specific performance qualifications remain open. Current fixture observations do not replace those historical measurements.
