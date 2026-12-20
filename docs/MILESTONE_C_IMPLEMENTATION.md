# Milestone C implementation record — 10 December 2026

**Delivered implementation and critical verification: DONE. Owner acceptance: ACCEPTED, 17 December 2026.**
The owner explicitly accepted the delivered implementation and completed critical qualification/
integration scope. The real Apple Silicon image and affected native, PostgreSQL, API and graph
journeys pass. Earlier dated statements that acceptance was pending are historical and are
superseded by this acceptance.

Deferred work remains recorded; acceptance does not turn unrun checks into passed results:

- Frozen evaluation: 12 deterministic cases plus the two representative scenarios.
- Independent technical review and any corrections it identifies.
- Optional owner code walkthrough; your acceptance is already recorded.
- Optional live-model quality evaluation, requiring separate authorization.


## Delivered source

- [AgentRuntime port and graphs](../backend/src/buildlens/application/agent_runtime.py): typed
  graph state, conditional routing, inherited per-invocation acquisition subgraph persistence,
  effect-free approval interrupts, targeted resume, synchronous durability, bounded invocations,
  and invocation-local tracing suppression.
- [Native state contracts](../backend/src/buildlens/domain/agent_runtime.py) and
  [workflow journal](../backend/src/buildlens/infrastructure/persistence/agent_runtime.py):
  opaque server thread binding, immutable request digests, project ownership, driver generations,
  decision records, exact effect identities, immutable results, cancellation admission closure,
  retained sanitized events, and recovery without automatic uncertain-effect redispatch.
- [Strict serializer](../backend/src/buildlens/infrastructure/runtime_serde.py) and
  [PostgreSQL saver composition](../backend/src/buildlens/infrastructure/runtime_checkpoints.py):
  pinned LangGraph 1.2.25, checkpoint 4.3.0 and PostgreSQL saver 3.2.1; explicit serializer
  allowlist; no pickle or JSON revival; bounded primitive payloads; native state validation
  before routing; dedicated schema/role; explicit setup; session advisory locking on the actual
  saver connection; storage reservations and database accounting for checkpoints, blobs, pending
  writes, and nested namespaces.
- [Native adapters](../backend/src/buildlens/application/runtime_native.py) call the existing
  Investigator and VerificationEngine. The Investigator adapter performs one metered agenda slice;
  the verification adapter drives a separately prepared native verification session. The graph
  never creates a verification oracle or edits a candidate by restoring graph state.
- [Migration 0028](../backend/alembic/versions/0028_agent_runtime.py) is additive after populated
  `0027`. Existing Plan, Build and provider-return records retain their bytes/digests.
- [API](../backend/src/buildlens/api/runtime_routes.py),
  [CLI](../backend/src/buildlens/cli/runtime.py), and
  [shared workbench panel](../frontend/src/components/runtime/WorkflowPanel.tsx) expose creation,
  inspection, advance, native-decision approval/resume, cancellation, recovery, retained events,
  scoped evidence and journal inspection. SSE reconnect reads a projection and event cursor;
  it never advances a workflow. Admitted invocations are shielded from request disconnect and
  remain owned by the application's two-slot worker pool through their deadline.
- [Retention](../backend/src/buildlens/infrastructure/runtime_maintenance.py) uses the saver's
  whole-thread deletion API only for expired terminal workflows with settled effect journals.
  Paused/active and uncertain-effect workflows remain intact. Native receipts and outcomes are
  retained independently. Default terminal graph history is seven days.
- [Native paired verification](../backend/src/buildlens/infrastructure/build_native_verification.py)
  defaults new checks to two repetitions in baseline/candidate then candidate/baseline order.
  Old grouped-order check definitions reopen with their original parameter/fingerprint semantics.
  Missing baseline observations leave comparative results unresolved.
- [Candidate reanalysis](../backend/src/buildlens/application/build_intelligence.py) derives
  changes, unique byte-identical renames and deletions from sealed inventories; uses baseline and
  candidate reverse imports; broadens invalidation for supported configuration changes; recomputes
  bounded declarations/imports; includes inventory/binding witnesses in its derived digest; and
  rechecks current Build authority before returning. It publishes no snapshot indexes.
- [Exploration contracts](../backend/src/buildlens/domain/runtime_exploration.py) define immutable
  profiles, concrete grant checks, guarded prefixes, scenarios, independently bound oracle inputs,
  and attempt provenance. [Deterministic policies](../backend/src/buildlens/application/runtime_localization.py)
  select discriminating probes and locate a qualified first measured divergence. These are tested
  library contracts, **not an enabled adaptive guest/browser executor**.

- [Native repair policy](../backend/src/buildlens/application/runtime_repair.py) keeps Build
  and VerificationEngine as authorities. It bounds rounds and exact repair paths, detects repeated
  failures without new discriminating evidence, retains the original check/environment inputs,
  and requires renewed owner review for each new comparison. Native verification recovery
  reopens signed completed receipts without rerunning the check; an uncertain execution is closed
  conservatively, rather than retried merely because the VM has stopped.

## Verification and its limits

The source-bound local receipts are retained under
`.buildlens-eval/reviews/milestone-c-20261208/`. See `verification.json` for exact hashes,
commands, environments and results. Earlier failed environment attempts are retained as well.

The affected backend unit selection passed 59 cases on Python 3.14. Frontend lint, TypeScript
build and eight affected workbench cases passed. Focused source lint and mypy passed. PostgreSQL
checks cover restart/resumption, competing drivers, native-publication-before-checkpoint recovery,
paused retention, native Verify integration, pairing/CSRF, cross-project access denial, a scoped
saver role unable to read native project tables, request replay, and projection-only reconnect.
Tracing credentials/endpoints are present in the recovery test; intercepted HTTP trace requests
remain zero. The tests use a stub native operation for control failure injection and label it as
such. They do not establish live-model quality.

The final Milestone B image was identified by its retained matching runtime-contract hash.
The real Apple Virtualization gate passed locked Python/npm/native ARM64 execution, TypeScript,
SQLite process restart/readback, and native verification/direct-application behavior. This is the
existing Alpine HTTP boundary, not a new Chromium/glibc qualification. A separate graph-to-real-VM
verification check and locked Python 3.11 check are recorded in the final verification receipt.

## Earlier implementation boundaries (10 December)

The following is the historical 10 December status. The 15 December source pass below
supersedes its remaining implementation items; its evaluation limits remain in force.

1. The opt-in `runtime.v2` repair definition now reopens only the original authorized Build tasks,
   presents exact native coding previews, executes separately approved model/actions, and rebinds
   the original frozen checks after a fresh material-impact review. Scripted and real ARM64
   failed-candidate-to-repaired-comparison checks pass without modifying the developer checkout.
   Version-1 persisted graphs remain dispatched unchanged. Investigator acquisition still invokes
   source agenda work rather than a runtime exploration episode.
2. A hash-pinned ARM64 glibc/Chromium root and locked Playwright 1.64.1 wheel overlay have been
   assembled into a read-only SquashFS without extracting Linux symlinks on the host. The new
   measured supervisor passed the real ARM64 workload clone/clone3-denial and normal-threading
   prerequisite. The fixed real renderer gate now passes actual sandbox/process inspection,
   broker isolation, denied resources, masked capture and confirmed teardown. Its earlier failed
   experiments remain retained. Registration requires namespace, browser and real-stack gates
   on the exact image/helper. See [the measured qualification](BROWSER_RUNTIME_QUALIFICATION.md).
3. Adaptive Investigator exploration contracts/policy are not connected to durable episode admission
   and the supervisor. Frozen Build reproduction/Verify, completed-action freezing and basic workbench
   controls now work. Adaptive selection, interventions, prefix reconstruction and minimization
   remain outstanding. Protected artifact transfer/masking passes the fixed component gate;
   application-scoped artifact retention and serving still need integration.
4. Candidate refresh now reuses Semantic recognizers, module-local architecture bindings, native
   Flow extraction and Impact syntax producers in the supervised source worker. Cached and clean
   Python/TypeScript results agree. Imported bindings remain unresolved without complete witnesses.
   Scoped runtime localization compares operator-bound inputs and protected observations, exposes
   missing HTTP hops, and ranks compatible candidate source witnesses without causal attribution.
   Adaptive backward investigation and its scored localization thresholds remain open.
5. The representative app at release 0.9.0, commit
   `e4022a9502a6b61c857e3cbdaddc69e7219c9d53`, now passes offline stack qualification smoke:
   committed locks and a measured package closure, TypeScript/Vite build, Python/native imports,
   managed PostgreSQL, actual migrations, startup, authentication and API create/read/delete with
   independent database checks. A sandboxed Chromium also logged in, created an item and observed
   its visible row, followed by independent database readback and trusted VM stop.
   Both separately preregistered scored properties remain open. The original unqualified record
   is historical; see [current qualification and adaptations](BROWSER_RUNTIME_QUALIFICATION.md).
6. The 12-case plus two representative-scenario evaluation packet has not been frozen or scored.
   No adaptive/static localization thresholds, performance comparison, live-model quality,
   independent technical review, owner understanding gate or explicit owner acceptance has passed.

The production runtime remains opt-in (`BUILDLENS_RUNTIME_ENABLED=false` by default). This is a
reviewable foundation and an explicit remaining-work record, not a release qualification.

## Walkthroughs and operator use

See [the operator guide and code walkthrough](RUNTIME_OPERATOR_GUIDE.md). It includes runnable
local checks for normal execution, persistent approval interruption and native effect recovery.

## Native browser integration — 10 December

Frozen browser jobs reuse native Build diagnostics, approval, verification journals and paired
comparison. The semantic driver accepts no arbitrary JavaScript or project-supplied commands.
It uses a sealed candidate tree and the measured offline dependency/fixture root. Each exact
action intent is retained before launch. Named targets are unique; ordinal targets bind an
explicit cardinality guard. Captures carry the actual protected observer's attribution.

Visible DOM properties support E2. The separate persistence recipe requires the admitted
application or datastore restart, a confirmed empty old process group, and a fresh independent
read-only database client before E3. The native host compares the independently approved oracle.
Process and namespace identifiers are excluded from property-comparison evidence digests.

The real native Build smoke repairs a private candidate and runs baseline/candidate then
candidate/baseline in four fresh VMs: both broken-baseline attempts fail; both repaired attempts
pass; the adjacent description observation remains correct. A separate datastore restart/readback
smoke passes. These are engineering fixtures, not the preregistered scored representative cases.
The workbench and CLI can freeze completed recorded actions without supplying expected values.
Expected-value review remains a separate Verify approval. Source-bound evidence is retained in
`.buildlens-eval/reviews/milestone-c-20261210/`.

The persistence loss fixture also passes paired native repair: both broken-baseline attempts
lose the saved row after the admitted restart, and both repaired candidates retain it. A
measured absence is a property violation; missing/ambiguous observations remain unresolved.
The focused current checks pass on Python 3.11 and 3.14; frontend tests, lint and build pass.
These receipts do not close the adaptive Investigator or evaluation requirements.

## Implementation-only follow-up — 15 December

- [Investigator episodes](../backend/src/buildlens/application/runtime_episode.py) connect
  `runtime.v3` to the existing Investigator lease/budget and Build Diagnostics journals. The
  explicit source binding is an approved Build run/checkpoint whose Plan snapshot matches the
  Investigator. The exact image environment, synthetic fixture, concrete actions, traffic and
  expiry are reviewed before dispatch. Source-only v1 and repair v2 dispatch remain available.
- Native Investigator reservations block source/model admission while an episode or its
  physical recovery remains outstanding. Startup and cleanup share the parent allowance.
  Exact operation IDs reopen results; lost acknowledgements retain charges and fencing.
  Recovery can close a stopped uncertain attempt without rerunning it. Late returns cannot
  revive cancelled or superseded work. Model previews are invalidated when evidence changes.
- The protected [selector](../backend/runner/guest/browser_policy.py) ranks competing
  predictions by distinctions, strength, cost and stable ID, with six selections at most.
  It performs no provider I/O. Each selected operation and its selecting policy/evidence
  digests are fsynced in the private guest journal before dispatch. The host commits the
  admitted action space before launch. A lost guest journal leaves the whole native operation
  uncertain, never eligible for automatic redispatch.
- The [driver](../backend/runner/guest/browser_driver.py) executes semantic actions and typed
  HTTP/DOM/console/network observations through the existing broker. Guarded prefixes stop
  reconstruction on changed observations. Protected FastAPI item JSON observations pair request
  and response fields using controller-generated request relationships. Missing or ambiguous
  relationships remain gaps. The opt-in `fastapi_boundary.v1` adapter is labeled as a diagnostic variant.
  Frozen Verify exports remove instrumentation and require fresh standard-mode corroboration.
  This adapter observes browser boundaries; it does not inject code
  into the application or claim an internal dynamic slice.
- [Reproduction validation](../backend/src/buildlens/application/runtime_reproduction.py)
  independently checks selection order, action hashes, evidence hashes and prefix guards before
  freezing the actual completed journal into an ordinary scenario. It supplies no oracle.
  Expected values still require the independent native Verify approval.
- Opt-in screenshots are masked, bounded to 24 KiB, hash/PNG validated before retention and
  served only through the project/run/attempt capture endpoint. They remain private and never
  enter model context. Build repair diagnostics now accept the same typed service jobs; the
  existing repair allowlist still binds their exact fingerprints. Their model projections
  contain observation digests and references, without raw captures, credentials or stderr.
- [Variants](../backend/src/buildlens/application/runtime_variants.py) preview one exact input
  intervention or up to three cumulative optional-step removals. Each approved batch uses the
  existing diagnostic budget, fresh fixtures and stable native identities. A shortened witness
  is retained only for the same measured property failure. Mixed/incomplete results stop the
  batch and leave attribution unresolved. A subsequent batch needs a new explicit approval.
- Candidate regions now retain import aliases and router mount declarations. Scoped reanalysis
  rebuilds supported Python and relative TS/JS import bindings with current source/target blobs,
  producer and sealed inventory witnesses. Configuration/inventory changes invalidate derived
  digests; missing, shadowed, external or ambiguous bindings remain gaps. No candidate facts are
  published into authoritative snapshot indexes.
- The workbench exposes episode bindings, exact approvals, masked capture access, model follow-up
  proposals and diagnostic variant previews. CLI `build runtime-variants` uses the same scoped
  API. Between-episode model suggestions remain proposals requiring another native grant.

The revised supervisor advertises `browser-discrimination.v1` in its protected stack gate.
Registration carries that capability only from the matching image's qualification receipt.
Old registrations cannot launch adaptive actions or captures. This source pass does not replace
or extend the older v13 VM qualification. Rebuild and run the existing three qualification gates
on the updated image before enabling its new capability.

Focused implementation checks: backend policy/journal/freeze/localization, candidate freshness,
legacy native Verify, coding-agent and CLI checks; frontend workbench checks, lint and production
build; source ruff/mypy; and Linux ARM64 supervisor compilation. See the [dated implementation check receipt](../.buildlens-eval/reviews/milestone-c-20261215/implementation-checks.json). Python 3.11, real-VM failure injection and PostgreSQL concurrency checks were not
rerun on this revision. Frozen scoring, consolidated release verification, independent review,
owner understanding and owner acceptance were excluded by the implementation-only instruction.

## Critical qualification and integration — 17 December

The [critical verification record](../.buildlens-eval/reviews/milestone-c-20261217/critical-verification.json)
identifies final image `0dea51961cbab254dd51b95b07e25517147b5bb7cb8f022c02203d482363b165`.
The namespace/thread, Chromium sandbox/broker/masking, and real-stack gates all passed on this
exact image/helper. Its protected registration advertises `browser-discrimination.v1`.

The final affected set passed 25 integration cases and 25 focused unit cases. A complete journey
uses real PostgreSQL native stores, a separate scoped saver role, project-scoped APIs, graph
approval/resume and the actual sealed guest. It observes the seeded visible mismatch, tests
competing API/UI predictions, serves a masked private capture, finds the protected response-to-DOM
divergence, and removes an optional probe in a fresh fixture while reproducing the same property
failure. Attribution remains unresolved. Both independently approved native comparisons pass
baseline/candidate/candidate/baseline: broken baselines fail, repaired private candidates pass,
and the adjacent visible property remains correct. A separate paired datastore case confirms
persistence across the admitted restart and fresh independent readback. Real cancellation confirms
VM stop and prevents redispatch under the original execution identity.

The new PostgreSQL recovery check found that a pending physical return could not later settle
when stop was confirmed. The store now permits that one-way transition, journals it separately,
and keeps active reservations out of completed-result projections. The real adaptive journey
also found that Playwright's request client used CONNECT, which the broker correctly denied.
The fixed typed API probe sends ordinary absolute-form HTTP to the same protected broker;
CONNECT remains blocked. Bounded helper stderr is retained privately for diagnosis.

The deleted temporary caches were rebuilt from retained pins. All 38 original base/tool packages,
the uncompressed kernel, template commit and 385 locked application artifacts were recovered
without substituting project dependencies. The first rebuilt stack lacked four pip-platform
packages; that stopped failure is retained, and the corrected image was requalified. The new
managed PostgreSQL 17.12 closure and its index provenance are retained explicitly. Earlier image
proofs were not reused as qualification of the changed image/helper.

All started native executions retained on the final image have stop records; its active
capacity marker is clear. Failed setup and driver attempts remain retained under their original
identities. This pass used no live model and performed no frozen scoring, independent review,
owner acceptance or global production enablement.

A final targeted check also exercises one changed description input against the real broker and
application. The required `Title *` label is normalized when reconstructing the exact request
body, so the reviewed traffic envelope changes with that one input. The new value is observed
while the original title failure remains. This is an engineering intervention check, without a
causal-attribution or scored-quality claim.

## Owner acceptance — 17 December

The owner explicitly confirmed acceptance with “i said accepted”. The delivered implementation
and the two completed critical verification tasks are marked done and accepted. The frozen
12-case/two-scenario evaluation and independent technical review remain deferred. The owner
walkthrough is optional follow-up; live-model quality evaluation remains optional and separately
authorized. No evaluation or review result has been inferred from acceptance.
