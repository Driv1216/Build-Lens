# Milestone B implementation status

The essential local workflow for Stages 21–23 is implemented: private candidates, bounded coding
rounds, sealed VM execution, separately approved verification, owner acceptance and direct APFS
checkout application. Local checks passed. Live-model engineering-quality assessment was excluded
at the owner's request to conserve credits. This is an operator-installed development runtime,
not a notarized release or a claim of universal correctness. The legacy general `run_test`
capability remains unavailable.

## Available product workflow

A terminal operator can preview an approved Plan's admitted source, prepare a matching private
baseline, approve its exact write grant, apply typed edits, complete implementation tasks,
inspect current candidate text and declarations, roll back, and recover interrupted operations.
The browser pairs with a short-lived, single-use project code issued by
`buildlens build pair PROJECT`. Its HttpOnly, SameSite cookie authorizes that project; mutations
also require a per-session CSRF value. Browser-origin requests cannot use the terminal bearer
credential. Pairing is process-local and server restart revokes sessions.

The coding controller uses approved requirements, task dependencies, native Plan analyses and
receipt identities, current candidate text, and bounded baseline architecture/flow/retrieval
queries. Baseline observations are labelled as baseline evidence. Candidate observations bind
the current checkpoint and stale observations are omitted from subsequent model context.
Every model round has an exact-content preview, expiring approval, configuration binding,
durable admission/token reservation and a single-use native outbound ticket. The model returns
one typed proposal. A separate native transition performs reads, scoped edits, confined diagnostics
or task completion. Diagnostic captures are hash-bound to signed execution receipts; screened,
bounded stdout/stderr excerpts can inform a later repair decision.
Scope amendments stop the controller. No model action can grant authority, run host commands,
accept work, assert a verification verdict or apply files to the checkout.

The API, `buildlens build` commands and `/build` workbench expose the same controls. Native
failures and repeated observations are bounded; interrupted requests preserve their charges
and require recovery. Late provider returns are retained separately from candidate publication.
Scripted-provider tests establish lifecycle behavior, not real-model engineering quality.

Enable `BUILDLENS_BUILD_ENABLED`, set a random operator credential of at least 32 characters in
`BUILDLENS_BUILD_OPERATOR_TOKEN`, and configure an existing owner-only absolute
`BUILDLENS_BUILD_WORKSPACE_ROOT` outside the source project. Coding rounds additionally require
`BUILDLENS_BUILD_GENERATION_ENABLED` and an existing supported provider configuration. Migration
0027 is required for the current controls. Execution additionally requires an owner-installed
`BUILDLENS_BUILD_RUNTIME_ROOT` outside the project and private candidate root. The configured developer database has not been
modified by the implementation checks; database tests use disposable instances and databases.

## Candidate identity, retention and scaling

Typed create/replace/delete/rename batches validate the entire result before publishing a new
checkpoint. They bind exact source bytes, ranges, executable bits and scope. Symbol replacements
require one exact declaration span from the current parser contract and blob. Path traversal,
sensitive paths, case/Unicode aliases, file/directory collisions and stale preimages fail closed.

Each run uses a private Git object store. Content addressing deduplicates blobs, trees and
checkpoints. A sealed index binds paths, byte hashes, modes, object identities and sizes to the
checkpoint. A bounded read or search reads selected blobs rather than hydrating every source
file. Every returned file is rehashed. Search pages report coverage, continuation and loaded
bytes; opaque source is retained but is not presented as searchable text.

Candidate declaration facts use separate database tables keyed by run, parser contract, path
and blob. They reuse the supervised Python and TypeScript producers and never update authoritative
snapshot pointers. Refresh is lazy and limited to requested files. Dependency invalidation visits
bounded pages, edges and nodes, exposing unresolved imports, unrefreshed files and frontiers.
These syntactic imports cannot close material impact or establish absence of dynamic effects.

Private object-store operations and collection share an OS lock. Collection is an explicit
cancelled-run operation. Baseline, current and every published rollback/evidence checkpoint stay
pinned; only unpublished refs and unreachable objects are reclaimed. Registered worktrees block
collection until their cleanup is established. A configurable storage quota stops further retention
before publication. Accepted history and displaced developer versions are not automatically deleted.

## Operational evidence and trust

Evidence authentication identifies the trusted speaker; it does not make every assertion true.
The verifier admits receipts only for the exact project/run/checkpoint/input/environment/specification,
check and evidence kind, authenticated by a pinned host Ed25519 root. Keys live in an owner-only
host directory and are never supplied to a workload. A receipt also binds the observer, oracle
identity, assertion source, oracle control and observation boundary.

| Tier | Admissible basis | Limits |
| --- | --- | --- |
| E0 claim | Workload/model assertions and test reports | Cannot independently satisfy correctness obligations |
| E1 execution | Host or authenticated supervisor observations of execution | Establishes execution/toolchain facts, not business correctness |
| E2 controlled | Protected host/guest oracle matching the approved check, outside candidate control | Supports the encoded static or behavioral check |
| E3 independent | Host-owned oracle observing an admitted narrow boundary | Required for critical behavior, security, persistence and contract obligations |

Critical persistence evidence requires an independently observed restart boundary. Contract
checks require a protocol boundary; security checks require an applicable protocol, containment
or persistence boundary. Merely signing captured candidate stdout cannot promote it to E2/E3.
The reducer requires every required check, treats conflicting observations as unresolved and
cannot return verified without mandatory obligations and resolved material impact. Host signing
and reducer rules are composed with a native runner. Its supported evidence is deliberately narrow:

- `exit`: E1 process/toolchain observations, including candidate-controlled test runners;
- `static`: E2 Python syntax parsing or TypeScript strict compilation with protected fixed arguments;
- `stdout`: E3 exact output for an explicitly owner-admitted application interface and supplied input;
  this admission is unavailable by default, and cannot be used to promote a test report;
- `http`: E3 host-owned exact status/body assertions through the protected guest-loopback relay;
- `persistence`: E3 exact protocol assertions before and after an observed process restart.

Expected values stay on the host. The guest receives only bounded inputs, not the correctness
oracle. Static checks reject candidate-selected compiler/test configurations. A stdio interface
admission asserts that the target is the actual application entry point; semantic adequacy of
this owner decision cannot be mechanically established. Encoded cases establish their specific
observations, not all behaviors of an arbitrary natural-language requirement.

Verification has its own exact specification approval, journal and physical-return store.
Implementation completion changes neither the verification verdict nor owner acceptance or
application. A check reserves both baseline/candidate jobs, repeat counts, output allowance and
active time before execution. Both revisions use the same admitted environment and specification.
Results distinguish fail-to-pass, regression, pre-existing failure, stable pass and missing baseline
targets; conflicting repeated observations remain unresolved. Recovery must
durably revoke its execution identity, serialize with start admission and confirm physical stop.
An empty process-list snapshot is insufficient. The execution-fence store prevents late starts;
a disappeared worker without shutdown evidence remains uncertain. A durable global VM-capacity
marker prevents new jobs after an uncertain worker loss, including across server restart. Recovery
cannot clear that marker with a different execution identity. Known shutdown permits staging-file
cleanup; captures, receipts and fence records remain retained. Unknown shutdown retains the sealed
inputs and blocks new physical work rather than silently releasing capacity.

Material-impact closure requires a separate owner review naming every exact changed path and its
coverage reasoning. It is bound into the verification scope and approved specification. Bounded
candidate imports do not automatically discharge this review; dynamic consumers and semantic
coverage remain owner-review assumptions. Missing mandatory evidence still prevents a verified
report and application.

## Execution boundary and feasibility

The host process and native VM helper are trusted. In the guest, the measured image, kernel,
PID-1 supervisor and explicitly protected oracle code are trusted. Repository commands, installers,
configuration, dependencies and test reports are untrusted workloads. A guest-kernel compromise
would invalidate guest-supervisor observations; authenticated transport is not hardware attestation.
Host observations (staged hashes, VM configuration, transport receipt, VM stop and host assertions)
remain distinct from supervisor-reported child state and workload-reported output.

The ARM64 supervisor runs each repository child as UID/GID 65534 in a separate filesystem root with no
supervisor state or inherited control descriptor. No-new-privileges and a thread-synchronized
seccomp policy deny VM sockets and privileged tracing/mount/namespace operations. Cgroups constrain
memory, CPU and process count before execution. The VM has no NIC, host mount, developer socket,
credential directory or host executable interface. Only the host initiates its protected virtio
socket. A private bootstrap key precedes child admission; HMAC messages bind direction, nonce,
job, request and monotone sequence. Malformed authentication is quarantined.

The independent HTTP interface admits at most two requests to explicit guest-loopback ports/paths,
fixed HTTP methods and bounded bodies/responses. The supervisor relays bytes; the host owns the
expected values and comparison. Persistence probes stop the workload cgroup, establish emptiness,
start a fresh application process, and then perform the second request. The relay has no proxy, redirects or arbitrary URL facility.
The host evaluates the assertion. This interface introduces no general guest or host network
access. The fixture is a bounded observation, not universal behavioral or isolation proof.

The feasibility gate passed on Apple Silicon on 7 December 2026. Its expanded dependency image
contains 38 signed Alpine ARM64 platform artifacts. Inside the networkless, non-root workload:

- pip installs a hash-locked Jinja2/MarkupSafe closure, including the ARM64 musl native extension;
- npm seeds a private cache from verified archives and runs frozen offline installation with
  lifecycle scripts disabled, including transitive packages and a local workspace package;
- the Linux ARM64 esbuild binary executes, TypeScript compiles and Node runs its output;
- Python exercises SSL/zlib and commits, closes and reopens SQLite state.

The host observed successful fixture execution and VM stop. Exact inputs, source hashes and
observations are retained under `.buildlens-eval/reviews/milestone-b-20261207/`. Earlier boot,
authentication-rejection, unsigned-package rejection and narrow-boundary observations retain
their original identities. These use development ad hoc helper signatures and HTTPS-sourced,
pinned fixtures. Repository jobs now use the same confinement with a sealed exact candidate layer.
The local installer copies immutable artifacts, signs the complete image manifest with a separate
installation Ed25519 key and pins the helper hash and public image root. Every job revalidates the
image/cache and stages a measured helper. Whole-image hashing and operator provenance are not
hardware attestation or an independently authenticated vendor release chain.

Dependency provisioning is explicit and offline. The requested candidate lock must byte-match the
lock admitted in the immutable image. Python uses hash-required binary wheels; npm uses frozen
installation, an image-supplied archive cache, disabled scripts and disposable workspace copies.
Unsupported lock formats, missing transitive artifacts or missing ARM64 native artifacts fail
rather than acquiring network or host execution. An operator prepares a different signed image
for a different closure; there is no automatic universal lock resolver or native build fallback.
Sealed inputs and the supervisor remain protected while installers execute as untrusted children.

## Budgets and stopping

Small/standard model, token, edit, diagnostic, verification, duration and VM allocations are
conservative configurable grants. Installation policy ceilings bound explicit extensions, which
bind the previous grant, generation and requested new allowance. Extensions preserve consumed
work and cannot reduce limits. Context acquisition uses the existing narrowed native ledger.
Successful observations settle measured source/time usage; interruption retains conservative
reservations. Model/input/output limits, context allowance, decision TTL and operation/model
request deadlines have installation settings. Profile names are not universal task-size limits.

## Direct checkout application and recovery

Application requires a current complete `verified` report, receipt reauthentication, exact candidate,
unchanged approved Plan, destination, Git identity and owner-reviewed file proposal. Acceptance is
its own explicit operation; implementation or verification alone cannot apply files. The model
has no acceptance, application or recovery-grant action.

The supported destination is an ordinary canonical Git checkout on APFS, on the same volume as
its private escrow. Linked worktrees, missing destination parents, unsupported file metadata,
hardlinks, symlinks, special files, nonzero filesystem flags and ambiguous rename deltas fail
safely. Current direct-application batches are limited to 128 changed files. Existing file modes,
UID/GID and platform provenance attributes are preserved; ACLs and other extended attributes
require review and are refused. New/replaced file modification times reflect application; original
metadata and bytes remain with the displaced inode. Byte-identical renames are represented by
scoped create/delete operations. More complex rename-only deltas require an amended grant.

Application validates descriptor-relative ancestor/device/inode identities and exact preimages,
then durably records acceptance, staged versions and each mutation intent. Replacements use APFS
atomic exchange; creation and deletion use exclusive rename. Files use fsync/F_FULLFSYNC and
containing directories are synced, including the escrow's parent before mutation. The Git index
and refs are observed and rechecked, never written. Application journals retain checksums and all
displaced versions; no automatic rollback or deletion can discard developer changes.

A cooperative lock serializes Build applications sharing a private root. It cannot lock out an
arbitrary editor, a different installation or Git. Stable ancestry and paused external writers are
explicit owner assumptions. Detected races stop, and actual displaced files remain in escrow,
including later writes through old open descriptors. There is no multi-file atomicity guarantee
or guarantee against future writes after the final observation.

Recovery compares actual target/escrow placements against the durable intent and inode/content/
metadata identities. A crash between exchange and journal completion can be established without
replaying the mutation. Partial staging, changed files, displaced-version changes or uncertain
placements remain `recovery_required`. Recovery never guesses a rollback or overwrites changes
just to finish. Further developer reconciliation requires inspecting retained versions and a new
reviewed candidate; the API deliberately cannot force a conflicting recovery.

## Operator workflow

1. Build the trusted ARM64 supervisor and native Swift helper from reviewed sources, sign the helper
   with the supplied Virtualization entitlement, and assemble an image with
   `scripts/build_supervisor_fixture.py --packages ... --inputs ... --manifest ...`.
2. Run `buildlens build install-runtime DEST KERNEL INITRAMFS MODULES SUPERVISOR HELPER` outside
   source and candidate roots. Resource defaults can be changed with `--vcpus`, `--memory-mib` and
   `--writable-disk-mib`; the native implementation supports bounded profiles and conservatively
   requires the ephemeral-storage allowance to cover guest RAM. There is no writable host share
   or persistent virtual data disk. Set `BUILDLENS_BUILD_RUNTIME_ROOT` to the installed directory.
3. Use the existing approved-Plan preview, prepare, grant approval and candidate controls. A model
   round separately previews and approves its exact outbound content. Use `buildlens build diagnose`
   for a registered guest job and `diagnostic-output` for retained observations.
4. `buildlens build verification PROJECT RUN prepare --payload CASES.json` creates a reviewable
   specification. `get`, `approve`, `advance` and `recover` operate on its `--session`. Each mutation
   supplies the current generation and fresh request UUID in its payload. Advance once per check,
   then once to finalize the report. Unsupported/missing obligations remain unresolved.
5. `buildlens build application PROJECT RUN preview --verification-id SESSION` returns the exact
   checkout proposal and confirmation digest. `apply --payload ACCEPTANCE.json` binds that digest,
   verification ID, current Build generation, request UUID and `quiescent: true`. `get --execution`
   inspects the journal; `recover --execution --payload ...` requires its current recovery digest.

The paired `/build` workbench exposes specification review, approval, execution, report, exact
application preview, explicit quiescence acceptance and recovery inspection. APIs remain disabled
until operator configuration is present. No developer checkout or configured developer database
was used as an application test target.

## Local verification and qualifications

On 7 December 2026, the final affected checks passed:

- 42 Build unit cases, plus the subsequent focused uncertain-capacity regression (43 distinct cases);
- two integration cases using the real Apple Virtualization runtime and disposable PostgreSQL,
  including locked Python/native-wheel provisioning, npm transitive/workspace/native ARM64 execution,
  fixed TypeScript compilation, SQLite process-restart probes, and the Plan-to-direct-application API flow;
- frontend lint/build and three workbench cases, including acceptance separation and the paused-writer gate;
- focused backend lint/type checks and guest compilation/vet.

The APFS tests use real atomic operations and an actual process exit after exchange but before
journal completion. They also exercise a non-cooperating writer and later writes through an old
file descriptor. These establish process-crash behavior, not a physical power-loss experiment.
Final evidence is recorded separately in `local-implementation-closure.json` under the existing
Milestone B review directory; earlier feasibility receipts retain their original identities.

Live-model engineering-quality assessment was explicitly excluded by the owner for this finish.
Scripted model rounds establish controller behavior, not real-model coding quality. External
independent product acceptance and a notarized/distributed release remain qualifications rather
than completed claims. UI polish, broad benchmarks and advanced mutation testing remain deferred
under the reduced scope. Earlier Stage 13–20 evidence and Stage 16 C5 qualifications are unchanged.
