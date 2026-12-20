# Revised Milestone F implementation handoff

20 December 2026 · Shared working tree based on `3d1cb5a`

**Status — Implementation pass with targeted verification.** The parent owns closure.
The four migrations, private media pipeline, visual contracts, workspaces and evaluation
hooks are in the checkout. Decoder, retrieval model, operating-system isolation, native
browser and production quality remain unqualified. No configured database, real provider,
VM, migration sweep or broad suite was used in this pass. No server or container was started.

## F0 decisions and measured evidence

| Question | Supported decision | Evidence and limit |
| --- | --- | --- |
| Decoder | Use a single local Docker worker by reviewed, immutable image ID. Fail closed without it. | Docker CLI at `/usr/local/bin/docker`. The local image listing failed with `dial unix /Users/drivyaanshyadav/.docker/run/docker.sock: connect: no such file or directory`. No daemon was started. No representative file passed through this boundary here. |
| Retrieval | Keep lexical search available and reuse supervised MiniLM for provisioned text vectors. Offer an opt-in local Qwen3-VL-Embedding-2B compatible 2,048-dimensional export for comparison. No production visual default has been selected. | The pinned MiniLM cache was present. Supervisor status returned `EMBEDDING_DEPENDENCIES_MISSING`. No local Qwen, SigLIP 2 or DistilVDR weights were found in the inspected HF cache. No embedding or comparative quality measurement ran. |
| Browser | Opt in to `visual-capture.v1` on the existing signed stack, with a separate qualification file bound to the environment. Deny work outside the measured allowance. | Synthetic transport and host processing measurements appear below. Real VM throughput, cleanup time and fit within a shared deadline remain unknown. No continuation or unconditional deadline increase was introduced. |
| Serialization | Use an optional digest-bound attachment to a new Plan revision, separate frozen checks, candidate-specific scopes and signed execution receipts. | Before and after the change the fixed `plan.v2` fixture serialized to SHA-256 `a15b8f88775eefd85b7e1dafc98457f3fd49b2c37a8f5db78f2d6b50f2a644e2`. The legacy browser fixture omits the added field. Historical database sampling remains pending. |

The backend environment used Python 3.14 with Pillow and NumPy. The project environment
lacked pypdfium2, Docling, PaddleOCR, Torch, Transformers and sentence-transformers.
Tesseract, Go and gofmt were absent from PATH. Swift was available for parsing. An
offline Python 3.13 uv attempt with sentence-transformers 5.1.1, Torch 2.8.0 and
Transformers 4.56.2 stopped during offline dependency resolution for requests and
charset-normalizer. No environment was replaced.

The bounded pre-edit lexical probe used the first 900 characters of each of 50 sorted
domain Python files, lowercased word sets and term overlap. Index construction took
5.724375 ms and three queries together took 0.055708 ms. The queries about task
budgets, structured engineering plans and obligation evidence returned
`build_budget.py`, `planning.py` and `build_verification.py` respectively. Process high
water was 64,978,944 bytes including earlier probes. These figures characterize only
that small synthetic exercise.

Synthetic RGB pages were white with the default Pillow font drawing “BuildLens Save
123” at x=10 every 42 rows. Inner and outer columns are nested base64 payload lengths.
Timings are local observations in seconds. The four round trips cover base64 alone.
Host processing separately validated each PNG, reconstructed RGB and compared one
deliberately changed pixel. Both comparisons found one change at [0,0,1,1].

| Physical pixels | PNG bytes | Inner | Outer | Four round trips | Validate and decode | Diff | Process peak bytes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1440 × 900 | 34,347 | 45,796 | 61,064 | 0.000692792 | 0.21289 | 0.08956 | 70,696,960 |
| 1170 × 2532 | 91,198 | 121,600 | 162,136 | 0.001744042 | 0.47681 | 0.22964 | 105,578,496 |

These samples exclude browser startup, service preparation, framing, VM transfer,
durability, repeated VM execution and RSS inside the guest. The desktop and mobile
captures already exceed the old 24,576-byte capture allowance. A high-entropy page
can exceed the new limit too. Oversized evidence is rejected.

The standard grant covers 16 verification jobs, 4 MiB output and 2,700 active seconds.
One two-repeat paired visual check reserves four physical jobs and 1,572,864 output
bytes. Three need 4,718,592 bytes before adjacent checks. A larger matrix needs an
explicit compatible budget ceiling and grant. The existing direct 60 s, graph 120 s
and invocation 150 s defaults are unchanged. Each advance checks the remaining shared
time against all four measured attempts before reservation. If measured profiles do
not fit, leave them disabled and evaluate a bounded continuation under the existing
journal and receipt rules. No VM fit is asserted.

## Implementation map

Paths below are relative to `backend/src/buildlens/` unless otherwise indicated.

| Phase | Implementation and ownership |
| --- | --- |
| F1 | `domain/multimodal.py`, `infrastructure/persistence/media.py`, `core/config.py`, `api/media_routes.py`, `api/main.py`, `api/trace_capture.py`. Explicit consent and SHA, project locks, private bytea, versioned publication events, paired operations, capped reads and recovery. |
| F2 | `infrastructure/media_decoder.py`, `backend/runner/media/{Dockerfile,decoder.py}`, `backend/scripts/qualify_media.py`, the page and region contracts, and the artifact inspector. Native PDFium glyph geometry, selective Tesseract, EXIF orientation, white alpha flattening and bounded top-left page projections. |
| F3 | `application/multimodal.py`, `infrastructure/media_encoder.py` and media persistence. Versioned vectors, page and region retrieval, grouped documents, overlap suppression, required evidence roles and gaps, existing RRF constant and a modality-weighted comparison. |
| F4 | `Media.associate`, `layout` and `topology`. Snapshot inventory, explicit component path and region binding, directed text arrows, unique-name architecture edge comparisons, reverse-only counterevidence, Flow and Impact links, observation and checkpoint relationships. Associations whose native authority changed are omitted. |
| F5 | `infrastructure/media_vision.py`, `domain/knowledge.py`, `api/knowledge_routes.py`, `infrastructure/persistence/{evidence,learning,project_memory,observatory}.py`, `infrastructure/langsmith_delivery.py`, Ask and private native tool receipts. Local-only evidence is excluded from external teaching, sharing and media experiment export. |
| F6 | `domain/{visual,planning,runtime_exploration}.py`, `application/{visual_coverage,builds,build_agent,build_diagnostics}.py`, `infrastructure/persistence/{visual,strategy_gate,builds}.py`, `api/planning_routes.py`. Reviewed pages, immutable coverage, Plan children, exact diagnostic jobs, no diagnostic edits or agent actions, revalidation and explicit settlement. |
| F7 | `backend/runner/guest/{browser_driver.py,browser_gate.go,service_episode.go}`, `backend/runner/macos/Feasibility.swift`, `infrastructure/{build_vm,runtime_artifacts}.py`, `backend/scripts/qualify_visual.py`. Existing authenticated stream and capacity fences, bounded viewport capture and renderer isolation checks. |
| F8 | `application/visual_comparison.py`, private observations and paired comparison. Both workspaces use `frontend/src/App.tsx`, `frontend/src/components/MediaWorkspace.tsx` and `frontend/src/components/media.css` at `/artifacts` and `/visual`. |
| F9 | `application/visual_debug.py` and the debug route. Candidate checkpoint and selected-path comparison, declaration fingerprints, lexical JSX ownership, bounded v3 source-map decoding, competing predictions and Milestone C probe selection. |
| F10 | `application/{build_obligations,build_verification,visual_coverage}.py`, `infrastructure/build_native_verification.py` and visual persistence. Exact required cases and functional guard fingerprints, paired baseline and candidate runs, host measurement, audit and material comparison identities. |
| F11 | `domain/experiments.py`, `infrastructure/evaluation/{media,platform}.py`, existing cluster-aware reporting, `backend/tests/unit/test_milestone_f.py`, `backend/tests/integration/test_multimodal_artifacts.py` and this report. |

### Migration chain

All four files are in `backend/alembic/versions/`. Each downgrade locks retained tables
and refuses destructive removal when evidence exists. The parent must verify the SQL,
transaction rollback and foreign keys on disposable PostgreSQL with pgvector.

1. `0037_evaluation_members` → `0038_multimodal_artifacts.py` owns revisions, blobs, extractions and events.
2. `0039_multimodal_intelligence.py` owns region indexes, vectors, relationships and interpretations.
3. `0040_visual_observations.py` owns references, protected observations and findings.
4. `0041_visual_verification.py` owns coverage, measurements and evaluation media groups.

### Operations and boundaries

All media routes are under `/api/v1/projects/{project}/media`. They use the existing
Build operator authorization and project-bound browser session with CSRF on mutations.
The media surface requires Build or Knowledge enablement. Responses use no-store.
Ordinary text-only routes keep their contracts. Private Plan reads without pairing
return metadata, and visual revision exports require authorization.

| Method | Relative paths |
| --- | --- |
| GET | collection root, `/artifacts/{key}`, `/artifacts/{key}/pages/{page}`, `/receipts/{key}`, `/references`, `/coverage/{revision_id}`, `/observations`, `/observations/{key}`, `/observations/{key}/image` |
| POST | `/admit`, `/reconcile`, `/artifacts/{key}/process`, `/artifacts/{key}/index`, `/artifacts/{key}/relationships`, `/tools/media_search`, `/ask`, `/references`, `/references/{key}/revoke`, `/compile`, `/coverage`, `/observations/{key}/compare`, `/observations/{key}/debug` |

Admission accepts PNG, JPEG and PDF up to 8 MiB with purpose, digest, policy and
optional parent. Each project has at most 256 non-abandoned revisions. Prior matching
original or canonical hashes and declared parents constrain disclosure. Known runtime
captures remain local observations. The lifecycle is reserved → staged → validated →
stored → published → available. Validation, extraction and canonical bytes commit
together. Publication and availability commit separately. Only available data can be
opened. A staged revision can be explicitly retried. Reconciliation examines at most
eight interrupted rows older than one hour, resumes durable work and abandons incomplete
staging. Private storage includes original, canonical and derived data. No directory
scanner, public blob URL or permanent background worker was added.

`BUILDLENS_MEDIA_DECODER_IMAGE` must be a reviewed local `sha256:…` image ID. The
controller disables pulls, network, host mounts, capabilities, writable root and
privilege escalation. It bounds CPU, memory, pids, files, tmpfs, response size and time.
The worker accepts at most 16 pages, 4,194,304 pixels per page and 16,777,216 total.
Host validation checks the digest, dimensions, chunks, CRCs and bounded deflate stream.
The fixed Docker executable path is specific to this installation. The operator must
supply and review the offline base and dependency versions.

The extractor uses heuristic line and section order, repeated-column tables, captions,
code, exceptions, continuations, references and explicit diagram arrows. OCR is
English-only for sparse or degraded pages. Arbitrary graphical connectors, complex
columns, rotated PDFs, full merged-cell semantics and dense mixed native/scan layouts
remain outside demonstrated support. External layout models were unavailable.
Declared derivative links and exact hashes cannot discover arbitrary undeclared crops.

`BUILDLENS_MEDIA_ENCODER_PATH` selects a local, reviewed SentenceTransformer-compatible
export. Local-only loading disables downloads and remote repository code. The optional
adapter runs on CPU in process and depends on the supplied export supporting images.
Its version identity uses local file metadata. Strong pinning, representative resource
measurements and production suitability remain review items. Text vectors use the
existing supervised MiniLM contract. Index calls add at most 16 vectors per enabled
encoder, preserve historical rows and join only matching current versions. Lexical
evidence is still available when models are absent. Packing reports intent, observation,
implementation, relationship, change, verification and counterevidence gaps. Individual
measurements and operator links cannot certify a build.

Ask uses local sizing and a digest over project, request, prompt, page digest, model,
limits and policy. Generation requires Ask enablement, `BUILDLENS_MEDIA_VISION_MODEL`,
an OpenAI credential, eligible evidence and the exact reviewed approval. There are zero
remote counting calls. A committed delivery-unknown reservation precedes the one
no-retry provider attempt. Output is an interpretation. The private native search tool
uses existing Result and Receipt schemas. Investigator receives a generic local source
task, with the private evidence linkage retained in the paired receipt. Private memory
requires a separately established current native claim. The handoff does not give the
unpaired Investigator direct multimodal reasoning or access to private media.

Reference approval is two-step and bound to a canonical design or specification page.
Revocation preserves the historical record. Named strategy review and the existing
approved-revision path revalidate reference authority for Build, verification, repair
and checkout. A diagnostic strategy binds the exact synthetic job, source snapshot and
sealed baseline. Use empty paths, directories and effects. Resolve outstanding physical
execution before cancelling the diagnostic Build to release the existing active-project
slot. A subsequent editing Build needs its own strategy and authority.

The new protocol allows 240–2,048 CSS pixels per axis, integral scale 1–3, at most
4,096 physical pixels per axis, 3.1 million pixels, 245,760 PNG bytes, 327,680 encoded
image bytes, 65,536 metadata bytes, 393,216 total output bytes and 524,288 outer base64
bytes. The original 480 × 270 / 24,576-byte capture, 65,536-byte legacy service ceiling,
1,024²-pixel and 2,048-axis historical validator, 4 MiB Swift and 8 MiB host limits
remain in place. Renderer isolation and shutdown must succeed. The guest sends no
raw HTML, AX tree, form values, network data or CSS text. It resolves one approved
role target and sends allowlisted geometry, booleans and declaration hashes. Masks
must agree before and after capture and validate against magenta pixels. Native and
reduced-motion modes require a repeat shot. Normalized and transient captures are
diagnostic. Missing AX correspondence remains unresolved. Masking cannot guarantee
detection of arbitrary secrets painted as ordinary page text. Only synthetic fixtures
are eligible.

Pixel differences, browser measurements, approved predicates and interpretation are
separate. Presence, layout, intersection, containment, painted evidence, sampled
occlusion, pointer trial, keyboard focus and functional outcomes remain distinct.
Paint evidence is conservative and reference-dependent. Hit samples do not prove
all pixels are unobstructed. Functional results require separately approved native
checks. Comparisons require the same semantic target, snapshot, environment and
policy. Responsive comparisons avoid direct pixel subtraction across differing extents.
The CSS witness supports a narrow literal, single-declaration subset. Unsupported
cascade mechanisms, contribution and causality stay uncertain. The debugger proposes
isolated changes and can compare repeated observations. It never actuates edits or
claims causal proof from source proximity.

Coverage freezes the requirement, page, scenario, viewport, state, target, capture
policy, measurement, region, tolerance and guard identities. Any missing case,
substituted identity, duplicate, semantic alias or absent guard denies preparation.
Repairs reuse original checks under a new candidate scope, impact review and approval.
Full receipts retain audit provenance. The repair comparison ignores incidental image
metadata and pixel noise within an unchanged verdict. A visual pass cannot override a
mandatory behavioral failure. Verified evidence still requires separate checkout
preview, owner confirmation, quiescence and current authority.

Evaluation adds source roots, original and canonical hashes, scenario, state, component,
mutation and document families to the existing serialized membership check. Shared
lineage must share a cluster. Explicit family assignments still require human review.
Fresh retrieval arms use `media_policy` of `lexical`, `minilm`, `rrf` or `weighted`
with native lexical execution mode. Registered authority includes a digest of matching
vectors and relationships. Missing model capability yields a gap. Fresh comparison
currently covers text queries against selected media. Image-query and multi-document
comparisons need additional corpus wiring for the automated trial executor. Retained
comparisons and equal-cluster reporting reuse Milestone E. No holdout results, quality
winner, production storage estimate or owner acceptance are claimed.

## Targeted checks performed

From `backend/` with `PYTHONPATH=src` the commands were

```sh
PYTHONPATH=src .venv/bin/pytest tests/unit/test_milestone_f.py tests/unit/test_frozen_browser.py tests/unit/test_build_verification_engine.py tests/unit/test_runtime_artifacts.py -q --tb=short
PYTHONPATH=src .venv/bin/pytest tests/unit/test_milestone_f.py::test_historical_bytes -q --tb=short
PYTHONPATH=src .venv/bin/pytest tests/unit/test_milestone_f.py -q --tb=short
.venv/bin/python -m py_compile runner/guest/browser_driver.py runner/media/decoder.py scripts/qualify_media.py scripts/qualify_visual.py
swiftc -frontend -parse runner/macos/Feasibility.swift
```

The first group initially had 31 passes and one incorrect fixture UUID. The single
historical fixture passed after correction. The group then passed 33 tests. The
Milestone F file alone passed 11 tests after adding signed guard assertions. The
final group passed **34 tests, zero failures**, including the additional diagnostic
authorization case. Each pytest invocation emitted the Starlette BlockingPortal
deprecation warning. These are overlapping runs. All four Python files compiled and
Swift parsed. Neither syntax check executed the runner.

The following zsh reproduction lists the exact scoped static inputs. Ruff fixed
ordering issues, then reported no remaining errors. A diagnostic mypy run with
`--python-version 3.14 --follow-imports=silent` reported existing casts and JSON
type differences. The final project-configured scoped run passed on 55 files after
including the needed dependencies and annotating new returns.

```zsh
cd backend
export PYTHONPATH=src
new=(src/buildlens/domain/{multimodal,visual}.py src/buildlens/application/{multimodal,visual_comparison,visual_coverage,visual_debug}.py src/buildlens/infrastructure/{media_decoder,media_encoder}.py src/buildlens/infrastructure/persistence/{media,visual}.py src/buildlens/infrastructure/evaluation/media.py src/buildlens/api/media_routes.py)
changed=(src/buildlens/domain/{knowledge,planning,runtime_exploration,experiments}.py src/buildlens/application/{builds,build_agent,build_diagnostics,build_obligations,build_verification}.py src/buildlens/infrastructure/{build_native_verification,build_vm,runtime_artifacts}.py src/buildlens/infrastructure/persistence/{builds,evidence,strategy_gate}.py src/buildlens/infrastructure/evaluation/platform.py src/buildlens/api/{main,trace_capture}.py src/buildlens/core/config.py src/buildlens/{api/knowledge_routes,infrastructure/langsmith_delivery,infrastructure/persistence/learning,infrastructure/persistence/project_memory,infrastructure/media_vision}.py tests/unit/test_milestone_f.py tests/integration/test_multimodal_artifacts.py src/buildlens/{api/planning_routes,infrastructure/persistence/observatory}.py)
deps=(src/buildlens/domain/{source,tools,build_verification,strategy_gate,build_run,build_execution,build_verification_session,build_agent,build_workspace}.py src/buildlens/application/{tools,tool_policy,tracing,experiments}.py src/buildlens/infrastructure/build_checkpoints.py src/buildlens/api/build_routes.py)
.venv/bin/ruff check --fix --output-format concise $new alembic/versions/{0038*,0039*,0040*,0041*}.py scripts/qualify_visual.py runner/media/decoder.py $changed scripts/qualify_media.py
.venv/bin/mypy $new $changed $deps
```

From `frontend/` both final targeted checks exited zero. The first lint attempt
found one unused destructured variable, which was removed.

```sh
./node_modules/.bin/eslint src/components/MediaWorkspace.tsx src/App.tsx
./node_modules/.bin/tsc --noEmit --strict --skipLibCheck --jsx react-jsx --module esnext --target es2022 --moduleResolution bundler --types vite/client src/components/MediaWorkspace.tsx
```

## Parent verification checklist

1. Use a disposable PostgreSQL 16 + pgvector environment only. Supply
   `BUILDLENS_TEST_ADMIN_URL` for pytest and point `BUILDLENS_DATABASE_URL` at a
   separate throwaway database for manual migrations. Never use the configured project
   database. From `backend/` run the following checks.

```sh
export PYTHONPATH=src
.venv/bin/pytest tests/unit -q --tb=short
.venv/bin/pytest tests/api -q --tb=short
.venv/bin/pytest tests/integration/test_multimodal_artifacts.py tests/integration/test_observability_platform.py tests/integration/test_runtime_episode_journal.py -q --tb=short
.venv/bin/pytest tests/integration -q --tb=short
.venv/bin/ruff check src tests alembic
.venv/bin/mypy
.venv/bin/python -W error::UserWarning -c 'from buildlens.api.main import create_app; from buildlens.core.config import Settings; app=create_app(Settings(database_url="postgresql+psycopg://test@127.0.0.1:1/test")); schema=app.openapi(); print(len(schema["paths"]))'
.venv/bin/alembic heads
.venv/bin/alembic upgrade head
.venv/bin/alembic downgrade 0037_evaluation_members
.venv/bin/alembic upgrade 0041_visual_verification
.venv/bin/alembic current
```

2. On another empty disposable database upgrade to 0037, seed retained project, Plan,
   Build, browser and evaluation history, record historical bytes and digests, upgrade
   to 0041 and compare. Test each new migration's downgrade refusal with populated
   tables, including transaction rollback, cross-project FK isolation, projected vector
   queries, concurrent duplicate admissions and crash reconciliation. The integration
   fixture stubs the worker and exercises actual persistence, revocation and related
   cluster rejection. Run it before interpreting any storage claim.
3. From `frontend/` run `npm run lint`, `npm run build`, `npm test`. Smoke-test
   pairing, expiry, cross-project denial, upload, retry, page overlays, references,
   revocation, Ask preview, source links, coverage, observations and debug at
   `/artifacts` and `/visual`. Recheck `/plan`, `/build`, `/claims`, `/memory`,
   `/explain`, `/runs`, `/evaluations` and `/failures`.
4. Review the offline decoder base, provision a digest-pinned image and test the
   real boundary. From `backend/` use the following operator-provided values.

```sh
docker build --network=none --pull=false --build-arg OFFLINE_BASE="$OFFLINE_BASE" -t buildlens-media-local runner/media
export BUILDLENS_MEDIA_DECODER_IMAGE="$(docker image inspect --format '{{.Id}}' buildlens-media-local)"
PYTHONPATH=src .venv/bin/python scripts/qualify_media.py "$BUILDLENS_MEDIA_DECODER_IMAGE"
```

   Check malformed, oversized, encrypted, rotated, scanned and mixed documents,
   timeout cleanup, no egress, no host mounts, memory limits and repeated storage
   growth. Supply separately reviewed local model exports for the frozen selection
   matrix. Measure text-to-page, image similarity, region localization, diagrams,
   error screens, source witnesses, latency, index construction time, RSS, disk and
   missing roles. Include SigLIP 2 and conditional DistilVDR when available. Run
   disjoint development, calibration and holdout groups with independent labels.
   Keep live vision and LangSmith checks separately authorized.
5. On a compatible Linux Go 1.24 builder run `gofmt -d browser_gate.go service_episode.go`
   and `go test ./...` from `backend/runner/guest/`. On the native Mac type-check,
   rebuild and sign the helper and reviewed guest/browser image using the existing
   installation procedure. From `backend/` run the following after prerequisites.

```sh
swiftc -typecheck -parse-as-library runner/macos/Feasibility.swift
export PYTHONPATH=src
.venv/bin/python scripts/qualify_browser_runtime.py "$INSTALLATION" "$BROWSER_BUNDLE"
.venv/bin/python scripts/qualify_service_preparation.py "$INSTALLATION" template09 --stack-smoke --register
.venv/bin/python scripts/qualify_visual.py "$INSTALLATION" "$WORKSPACE" "$RUN_UUID" "$FIXTURE_DIGEST"
BUILDLENS_TEST_NATIVE_RUNTIME="$INSTALLATION" .venv/bin/pytest tests/integration/test_build_native_runtime.py tests/integration/test_runtime_vm_cancellation.py tests/integration/test_runtime_repair.py -q --tb=short
```

   The visual probe runs two groups of four attempts on an identical sealed fixture.
   It requires the Items link at both profiles, stable evidence, matching pixels and
   clean shutdown. Check missing mobile navigation explicitly. Measure full paired
   deadlines, interruption, stale references, masked inputs, phase coherence, repair
   deduplication and checkout separately. Validate both direct and graph execution.
   Remove disposable services and containers. Finish with the owner walkthrough.

## Preserved earlier qualifications

[Milestone E](MILESTONE_E_IMPLEMENTATION.md) and [CURRENT_STATE](../CURRENT_STATE.md)
remain authoritative. Stage 16 C5 owner acceptance, earlier independent reviews,
Milestone C frozen evaluation and Milestone D hardening remain open. E recorded three
pre-existing integration issues. The head assertion in `test_build_workflow.py:242–245`
expects 0032, the exception in `test_agent_runtime.py:78–79` differs from
`RuntimeConflict`, and its passwordless role at lines 227–229 assumes trust rather
than SCRAM. These were not rerun here. The new intended head is 0041. The iCloud
`UF_HIDDEN` issue still requires `PYTHONPATH=src`. The existing environment and
`flow_trace 2.py` were left in place. Prior live-provider, real-model, live LangSmith,
native VM and browser smoke checks remain open.
