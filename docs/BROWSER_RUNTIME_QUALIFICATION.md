# Local browser component qualification

**17 December update:** the revised image and its adaptive production journey now pass real
Apple Silicon qualification and the affected integration checks. The exact image, registration,
paired visible/persistence reports, cancellation result and scope limits are retained in the
[critical verification record](../.buildlens-eval/reviews/milestone-c-20261217/critical-verification.json).
Earlier dated component and preparation sections below retain their original historical scope.
Frozen scoring and independent review remain deferred. The delivered implementation and critical
verification scope was explicitly owner accepted on 17 December.


The fixed Chromium component gate passed on Apple Silicon on 9 December 2026. This
qualifies the measured fixture boundary. The pinned representative stack also passes its
offline build, migrations, authentication and API data smoke. Application exploration,
frozen browser verification and milestone acceptance remain open.
The component result alone enables no application browser operation. Separate explicit
registration admits frozen native Build jobs after all three exact-image gates pass.

The retained source-bound record is
`.buildlens-eval/reviews/milestone-c-20261209/browser-component-gate.json`. It includes the
signed image, read-only root identity, protected observations, exact commands and log hashes,
masked capture identity, earlier failed experiments and scope limits. The first experimental
installation lacked a retained trusted stop result and remains fenced. The supported qualifier
now uses the native capacity lease and retains that fence whenever physical stop is unknown.

The final component image uses two vCPUs and 4 GiB. It passed:

- workload `clone` namespace-flag denial, `clone3` denial with ordinary-thread fallback,
  and normal Go OS-thread creation;
- actual Chromium renderer UID, zero capabilities, `no_new_privs`, separate user/PID
  namespaces, and renderer seccomp above the measured browser filter baseline;
- an explicitly sandboxed headless Chromium launch through its private control pipe,
  with no TCP developer-tools port and only the loopback interface;
- denied controller files, hidden controller process memory, denied creation/inheritance
  of host vsock transports, and rejected unexpected inherited descriptors;
- an application fixture in a separate PID/network/IPC/filesystem scope and cgroup;
- protected broker routing to its admitted service namespace, exact origin/method/path/body
  admission, conservative request/byte budgets, every-hop redirect checks, background and
  subresource denials, rejected proxy tunnels and oversized responses;
- bounded authenticated PNG capture with private-field masking, CRC/deflate/dimension/hash
  validation before private retention, followed by visual inspection of the masked fixture;
- empty browser/controller and application cgroups and an observed stopped VM.

On this exact image, the original native path also passed offline hash-locked Python wheels,
npm transitive/workspace/native binary execution, TypeScript, and SQLite application restart
and readback. This is a compatibility check, not qualification of a PostgreSQL restart property.

## Reproducing the operator gate

The operator prepares public inputs outside repositories. The image is a pinned
`mcr.microsoft.com/playwright/python:v1.64.1-noble` Linux ARM64 manifest, plus the separately
locked Playwright Python wheel closure in `backend/runner/browser/requirements.lock`.
The builder never executes image commands or extracts image symlinks onto the host. Linux
paths and whiteouts are resolved in a virtual overlay and streamed to a trusted SquashFS
builder. Setuid/setgid bits and image device nodes confer no authority.

Use the preparation and assembly commands with canonical, operator-owned private directories:

```sh
python backend/scripts/prepare_browser_root.py /absolute/private/browser/oci
uv pip install --target /absolute/private/browser/site --python-version 3.12 \
  --python-platform aarch64-manylinux_2_28 --only-binary :all: --require-hashes \
  -r backend/runner/browser/requirements.lock
python backend/scripts/assemble_browser_root.py /absolute/private/browser/oci \
  --playwright-site /absolute/private/browser/site \
  --lock backend/runner/browser/requirements.lock \
  --mksquashfs /absolute/trusted/mksquashfs
```

The image builder must compile the current Linux ARM64 supervisor with its embedded fixed
controller, retain the existing signed Alpine platform closure and measured kernel/modules,
and sign the resulting image through the existing operator installer. The macOS helper must
be compiled from `backend/runner/macos/Feasibility.swift`, signed with the supplied
Virtualization entitlement, and pinned in that installation. These are operator actions;
repository or model input cannot choose these binaries, image roots or trust keys.

Run the supported fixed gate with the backend Python environment:

```sh
PYTHONPATH=backend/src backend/.venv/bin/python backend/scripts/qualify_browser_runtime.py \
  /absolute/private/installation /absolute/private/browser/oci
```

It first runs the workload namespace/threading prerequisite, then the browser/broker fixture.
It copies and verifies the measured helper, validates signed boot artifacts, owns the native
capacity lease, records an execution intent, and requires trusted physical-stop evidence.
A malformed report or unknown shutdown cannot enable a profile. Captures and receipts remain
under the installation's private `jobs/<execution>/` directory. The result deliberately reports
`application_profile_enabled: false`; it is not an application execution endpoint.

The original-path compatibility check is separate:

```sh
cd backend
BUILDLENS_TEST_NATIVE_RUNTIME=/absolute/private/installation \
BUILDLENS_TEST_NATIVE_INPUTS=/absolute/private/original-locked-inputs PYTHONPATH=src \
  .venv/bin/python -m pytest tests/integration/test_build_native_runtime.py -q
```

## Representative preparation

The exact template 0.9.0 archive, commit
`e4022a9502a6b61c857e3cbdaddc69e7219c9d53`, retains its committed frontend and backend lockfiles.
The inert closure contains 385 verified target-compatible artifacts, 159,037,632 bytes.
No host application, dependency lifecycle hook or build ran during preparation. Foreign-platform
entries and dependencies bundled in a locked parent archive are recorded explicitly.

The current managed PostgreSQL input set pins PostgreSQL 17.12 and eleven vendor packages
from the same frozen Alpine 3.23 indexes as the admitted base. Vendor signatures were checked
by the guest package manager. The first nine-package set was insufficient: the real migration
requires `uuid-ossp`, supplied by the same-version contrib package and its locked dependency.
The failed attempt and trusted VM stop remain recorded.

The current source-bound record is
`.buildlens-eval/reviews/milestone-c-20261209/representative-qualification.json`; earlier
unqualified preparation records remain historical. The real guest smoke passed the committed TypeScript/Vite build (17 public assets), locked
Python/native imports, all four Alembic migrations, startup, password authentication and API
create/read/delete. Fresh, separately privileged PostgreSQL clients checked stored values and
deletion independently. The managed database, application and compiled frontend have distinct
identities, namespaces and resource groups. A sandboxed browser logged into the actual compiled
app, created an item, and observed its visible table row. A fresh read-only PostgreSQL client
independently observed the exact submitted title and description. Browser/service cgroups emptied
and the helper observed a stopped VM. The login broker validates exact unique form fields across
volatile multipart boundaries and privately binds the observed bearer to that API origin.
This is qualification smoke, distinct from the two still-unregistered scored properties. It
does not establish persistence across a service restart or an enabled production browser workflow.

## Frozen Build scenarios

Run the namespace/browser gate and real-stack smoke on the installed image, then explicitly
register the exact profile:

```sh
PYTHONPATH=backend/src backend/.venv/bin/python backend/scripts/qualify_service_preparation.py \
  /absolute/private/installation template09 --stack-smoke
PYTHONPATH=backend/src backend/.venv/bin/python backend/scripts/qualify_service_preparation.py \
  /absolute/private/installation template09 --register
```

Registration binds the installation's exact image and helper to its retained stopped-VM proofs.
A changed image/helper invalidates registration. Reference source remains a qualification fixture;
application execution uses the separately sealed Build candidate and matching committed locks.
Set the Build operation timeout to at least 120 seconds when using the direct four-attempt Verify
API/CLI. The graph's existing 120-second native invocation passed the measured paired browser smoke.
Each individual episode is capped at 120 seconds and charged to the parent native allowance.

`backend/tests/fixtures/runtime/template09-browser-job.json` is the closed example job. Submit it
with the existing `buildlens build diagnose PROJECT RUN GENERATION JOB_JSON`, or review and run it
in the Build workbench. `buildlens build freeze-scenario PROJECT RUN EXECUTION` reads the completed
actions. Freezing returns no expected-value oracle. Register a separately reviewed native
`kind: browser` check with an expected JSON observation map for E2. For independent persistence,
set scenario `restart` to `application` or `datastore`, supply its `readback_title`, and use
`kind: browser_persistence`; the expected map must also bind `datastore` to the expected stored
description. Native Verify retains two repetitions per side and its paired order.

Missing targets, cardinality changes, incomplete setup, denial, timeout and uncertain cleanup
remain unresolved. The original Milestone B source/dependency path remains separately checked.
Adaptive Investigator probing, automatic minimization and the scored evaluation are still open.

For a recorded diagnostic, `buildlens build localize-runtime PROJECT RUN EXECUTION BINDINGS_JSON`
compares approved input steps with protected observations and finds bounded compatible source
witnesses. For example, bind `name: item.title`, `input_step: title`, `observed_step: visible`,
and `source_terms: [title]`. The request file wraps these entries in `bindings`. The workbench
exposes the same read-only analysis. Request/response fields that were not measured remain
explicit gaps; source witnesses are not definitive causal attributions. The browser check's
`expected_stdout` field contains the independently reviewed JSON map of observation IDs to values.
