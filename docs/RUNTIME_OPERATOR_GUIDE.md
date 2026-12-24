# Production workflow operator guide

This guide describes the implemented Milestone C foundation. Read the
[implementation status and unmet gates](MILESTONE_C_IMPLEMENTATION.md) before enabling it.

## Install and explicitly upgrade

Use the locked Python dependencies:

```sh
cd backend
uv sync --locked --extra dev
.venv/bin/alembic upgrade head
```

`alembic upgrade head` applies additive migration
`0028_agent_runtime`. Use the same database as native BuildLens. Create a separate PostgreSQL
LOGIN role for the saver, with no superuser, role creation or database creation privilege. Give
it a private local authentication credential using your installation's normal role provisioning.
The application does not create login credentials.

Run setup as the native schema owner, **during an upgrade, never per application startup**:

```sh
buildlens runtime setup-checkpoints buildlens_graph_runtime
```

[Setup](../backend/src/buildlens/infrastructure/runtime_checkpoints.py) calls the pinned supported
`AsyncPostgresSaver.setup()`, installs version 1 accounting, revokes public schema access, and
scopes the saver role to checkpoint tables and read-only storage/schema metadata. It cannot read
native project, approval, receipt or journal tables. The native application role registers storage
reservations. A saver schema/version mismatch stops an invocation before effects.

Configure the operator's existing Build pairing/authentication and separate saver connection:

```text
BUILDLENS_BUILD_ENABLED=true
BUILDLENS_RUNTIME_ENABLED=true
BUILDLENS_RUNTIME_DATABASE_URL=postgresql://buildlens_graph_runtime:…@localhost:5432/buildlens
```

The saver must use the same host, port and database with a different role from native persistence.
Do not put credentials in workflow payloads. Existing Build workspace/image setup is required only
for the native Build/Verify operations that use it. No browser profile is available.

## A normal investigation journey

Create a native Investigator context with automatic native slices disabled:

```sh
buildlens investigate start PROJECT intent.json --no-advance
```

Use the returned native investigation ID and exact snapshot UUID in `workflow.json`:

```json
{
  "generation": 0,
  "request": "a-fresh-request-uuid",
  "spec": {
    "definition": "investigation",
    "native_run": "the-native-investigation-uuid",
    "revision": "the-exact-snapshot-uuid",
    "max_steps": 24
  }
}
```

```sh
buildlens runtime create PROJECT workflow.json
buildlens runtime inspect PROJECT WORKFLOW
buildlens runtime control PROJECT WORKFLOW advance mutation.json
buildlens runtime events PROJECT WORKFLOW --after 0
```

`mutation.json` supplies a fresh `request` UUID and current `generation`. Repeat explicit advances
while the projection is paused with no pending native decision. Opening, refreshing, connecting,
or reconnecting does not execute another operation. `/investigate` offers the same controls after
operator pairing. Choosing production control disables its direct automatic source slicing.

## Code path: state, graph, checkpoint and native effect

[GraphState](../backend/src/buildlens/domain/agent_runtime.py) contains definition version, exact
revision/native run references, bounded step allowance, phase and pending/consumed decision
references. Evidence/finding maps use deterministic `merge_refs`: at most 128 immutable stable IDs;
conflicting payloads for an existing ID fail. Routing and revision are single-writer scalar fields.
Native provider bodies, credentials, captures and execution grants are absent from graph state.

[construct_graph](../backend/src/buildlens/application/agent_runtime.py) builds `resolve`, the
shared acquisition subgraph, `approval`, and `pace`. Resolve reads the native context. Conditional
edges end on completion/failure/scope change/budget exhaustion, route an exact pending decision to
an interrupt, or perform one native acquisition. The shared graph is compiled with
`checkpointer=None`, so a parent's saver persists its per-invocation namespace, including an
interrupt. A pace interrupt returns control after each bounded native step.

The coordinator resolves `(project, workflow)` through
[WorkflowStore](../backend/src/buildlens/infrastructure/persistence/agent_runtime.py) to an opaque
server-generated thread ID. It holds a PostgreSQL session advisory lock on the **same connection**
used for checkpoints. It admits a new native driver generation and invokes the version-bound
implementation using `durability="sync"`. The connection probe shares the saver's lock so it
cannot interleave with PostgreSQL pipeline writes. Loss of this connection ends its checkpoint
writes. Restored graph state is validated against the native workflow before routing/effects.

Before dispatch, `acquire` reopens the stable operation ID derived from workflow and step. A
completed journal entry supplies its recorded result. An uncertain entry is settled by the native
service and is never dispatched again. New work records exact input digest, native
request ID and driver fence before invoking a service. Native services still enforce approvals,
CAS/leases, policy and their physical execution fences. A graph position supplies no native grant.

## Approval and resumption

The graph's approval node performs no effect before `interrupt`. Its suspended value contains
only phase and pending native decision reference. Inspect the exact native preview in the existing
Investigator or Verify workbench. For Verify, prepare and review the CheckSpecs and independent expectations through the existing native
verification preparation UI/API first. The graph decision then calls native approval. Create a
`verification_repair` workflow with its native Build ID, exact candidate checkpoint and
`verification` session UUID. Without a `repair` policy this preserves the version-1 Verify-only
behavior. An explicit `repair` policy (for example `{"max_rounds":2,"paths":["service.py"]}`)
creates `runtime.v2`. Each native reopening, model request, proposed action and new comparison
requires its own exact approval. Use the workbench preview to inspect the native grant, frozen
checks, changed paths and remaining budget. Rebinding the original checks to a repaired head
also requires a fresh owner impact review. The graph cannot change those checks or apply edits
to the developer checkout. An uncertain verification execution closes conservatively unless
native recovery reopens authenticated completed evidence or proves non-execution.

Create a native decision record using `buildlens runtime control ... decisions decision.json`:

```json
{
  "generation": 1,
  "request": "a-fresh-decision-request-uuid",
  "confirmation": "the-reviewed-native-preview-or-verification-approval-digest"
}
```

Resume with another request UUID, current workflow generation and returned decision ID:

```json
{
  "generation": 1,
  "request": "a-fresh-resume-request-uuid",
  "decision": "the-returned-native-decision-uuid"
}
```

The service validates project, workflow, exact pending reference, expiry and consumption before
resuming the targeted LangGraph interrupt. Effect admission compares the concrete native preview
and confirmation again. A replay of the same mutation reopens its native intent; changed inputs
conflict. The graph does not expose thread IDs, checkpoint IDs, namespaces, forks or state updates.
The HTTP path can prove application restart/cgroup emptiness through the existing protected
supervisor. Browser-specific teardown is not implemented or claimed.

## Recover a committed effect before its graph checkpoint

Inspect the run and `GET /api/v1/projects/PROJECT/runtime/workflows/WORKFLOW/journal`. This projection
shows operation ID, step, driver, input digest, status and result digest without native payloads.

If the process stopped after native publication but before the graph checkpoint, recover with a
fresh mutation UUID and current generation. Recovery takes the saver lock, increments the native
driver, restores the previous graph position, and reopens the same operation ID. A recorded native
result is republished without executing again. Otherwise the native service settles the step:

- A step that never began left its approval or budget as it was. The workflow offers it again.
- An interrupted model round, edit or diagnostic goes through its native recovery under request IDs
  derived from the operation, so the workflow still owns the Build. Its charge is kept.
- A verification check with a protected completion is reopened. One with an unknown effect closes
  its session. The next attempt is a new session with a new impact review and approval. After three
  such sessions the workflow ends as `failed`.
- A stale, expired or too short decision returns the workflow to the approval it was waiting for.

If physical work may still be running, the run remains `recovery_required`; recover again once the
VM has stopped. Stop confirmation does not turn an unknown effect into confirmed non-execution.
A Build change made outside the workflow still stops it with `RUNTIME_REPAIR_EXTERNAL_BUILD_CHANGE`.
The one exception is verifying the workflow's own frozen session elsewhere, for example as jobs.
Do that when a step is refused with `VERIFICATION_DEADLINE_INSUFFICIENT`, then recover the workflow.
A workflow can also end as `partially_verified`; see `MILESTONE_B_IMPLEMENTATION.md`.
Use the native verification/VM recovery controls to inspect and reconcile physical work. Do not
manually edit graph checkpoints or clear a capacity fence.

Cancellation commits admission closure and revokes its driver before native cancellation/fencing.
Late native returns retain their original journal identity and cannot advance the cancelled run.

Runnable control-boundary examples, using a disposable PostgreSQL admin URL, are:

```sh
cd backend
export BUILDLENS_TEST_ADMIN_URL='postgresql+psycopg://LOCAL_TEST_ADMIN@127.0.0.1:PORT/postgres'
PYTHONPATH=src .venv/bin/python -m pytest tests/integration/test_agent_runtime.py -q
PYTHONPATH=src .venv/bin/python -m pytest tests/integration/test_build_workflow.py -q
```

The first file exercises normal bounded work, persisted subgraph interruption, reconstruction,
competing drivers, a crash after native publication, retained paused state, quotas, native role
scope and read-only reconnect. Its injected native actions are explicitly scripted control evidence.
The second uses real native Plan/Build/Verify services. To execute the admitted ARM64 guest path,
set canonical absolute `BUILDLENS_TEST_NATIVE_RUNTIME` and `BUILDLENS_TEST_NATIVE_INPUTS` paths
before running it. It uses a scripted coding provider and makes no live-model quality claim.

## Streaming, local tracing, retention and recovery bounds

`GET .../WORKFLOW/stream?after=CURSOR` sends a current projection then retained sanitized events.
It is read-only and checks the paired session throughout streaming. A disconnected request cannot
start another episode. Already admitted invocation tasks remain owned by FastAPI and the bounded
worker pool through their deadlines. Local shutdown waits for those tasks before closing services.

`tracing_context(enabled=False)` wraps restored, streamed/progress-producing, resumed and failing
invocations. Graph configuration contains only the application thread binding, empty callbacks and
bounded recursion. There is no request-provided configuration/exporter path. Provider requests
remain behind native exact disclosure approvals and the existing outbound gate.

The installation defaults reserve 32 MiB per admitted graph thread, capped at 128 installation
threads / 4 GiB reserved serialized checkpoint allowance and 32 project threads / 1 GiB. Before an
invocation, four MiB must remain available to stop/checkpoint. Database triggers account for actual
serialized changed rows, including subgraph writes. Caps stop admission; they do not evict pauses.

```sh
buildlens runtime maintenance PROJECT
buildlens runtime maintenance PROJECT --payload maintenance.json
```

The first command reports project usage. The explicit mutation payload collects eligible terminal
threads using `adelete_thread`; it retains native records and refuses paused/running/unsettled
workflows. Default expiry is seven days, configurable with
`BUILDLENS_RUNTIME_TERMINAL_HISTORY_DAYS`. Native artifact retention remains independent.

## Stage 25 boundaries

[ServiceProfile, ExplorationGrant, Scenario, FrozenOracle and RuntimeAttempt](../backend/src/buildlens/domain/runtime_exploration.py)
are bounded immutable contracts. [Probe ranking and divergence comparison](../backend/src/buildlens/application/runtime_localization.py)
perform no model calls. Concrete grants bind project/revision/profile/fixture/action, effects,
traffic, expiry, prefix guards and work limits. These libraries are not an installed executor.

Candidate `POST .../builds/RUN/candidate-reanalysis` takes an exact current checkpoint and bounded
runtime anchors. It derives changed inventory itself and marks baseline bindings historical.
Supported refreshed facts are declarations/imports only. Native obligations and owner material
impact review remain required; a complete scoped import walk cannot close that review.

The retained representative-app manifest marks the requested release unqualified and records all
inspected input hashes. No browser, localization scoring, representative scenario, model quality
or owner-acceptance result should be inferred from these infrastructure examples.

## Adaptive Investigator episodes (runtime v3)

Create an investigation workflow with an optional `spec.exploration` binding:

```json
{
  "build_run": "<approved Build UUID>",
  "checkpoint": "<sealed Build checkpoint digest>",
  "environment": "<qualified native environment digest>",
  "job": { "recipe": "browser_scenario", "scenario": "<reviewed typed scenario>" }
}
```

Use the full existing browser job schema in `job`; the abbreviated example above describes
its nesting. The Build Plan must refer to the Investigator's snapshot. The workbench accepts
the binding, and `buildlens runtime create PROJECT payload.json` uses the same API. Creation
reserves no VM. Advance reaches a native approval interrupt; inspect its preview, approve the
exact digest, and resume with the native decision ID using the existing runtime commands.

The scenario's `exploration` contains version `browser-discrimination.v1`, a timezone-aware
`expires_at`, at most 24 concrete probe candidates, `max_probes` at most six, and optional
`prefix_guards`. Each candidate contains an `action`, bounded `predictions` (hypothesis,
canonical value digest, strength), cost and optional-step declaration. Supported actions are
semantic browser interactions, DOM, a registered item API GET, console categories and bounded
network status observations. API traffic must also appear in the broker envelope. A probe
cannot grant itself another destination, body, credential or effect.

The protected selector and journal live in [browser_policy.py](../backend/runner/guest/browser_policy.py).
The [native episode adapter](../backend/src/buildlens/application/runtime_episode.py) reserves
Investigator work before calling existing Diagnostics. The existing graph effect record and
Build execution record supply stable identities and uncertain-return recovery. Reconnecting
reads those records. Another episode requires a fresh native grant and fixture. Model proposals
appear separately after teardown and never execute through the model-response parser.

Set `scenario.observation_mode` to `fastapi_boundary.v1` to opt into the protected FastAPI
item-field adapter. Its request/response relationships are controller generated; its observations
remain a diagnostic variant. Localization requires exact pairing and ordering and keeps
ambiguous hops unresolved. The frozen export removes this instrumentation: native Verify
requires fresh standard-mode comparisons to corroborate the behavior. No instrumented result
alone establishes a definitive cause.

Set `scenario.capture` to true for a masked local PNG crop of the upper-left 480×270 viewport
region. It is limited to 24 KiB and may leave the failure outside the capture. No screenshot is
sent to a model. After completion, paired operators can read
`GET /projects/{project}/builds/{run}/diagnostics/{attempt}/capture` through `/api/v1`.
The endpoint verifies the native receipt scope, content hash and PNG structure before serving.
The existing `/scenario` endpoint validates the completed selection journal and exports actions
without an oracle. Review expectations through native Verify separately.

For bounded reproduction variants, send property bindings and either `optional` step IDs
(at most three cumulative removals) or `input_step` and `value` to
`POST .../diagnostics/{attempt}/variants/preview`. Review the exact returned jobs and digest.
Use that digest as `confirmation` with the original generation and a request UUID at
`POST .../diagnostics/{attempt}/variants`. `buildlens build runtime-variants PROJECT RUN ATTEMPT
payload.json --preview` previews; `--no-preview` submits the reviewed payload. A batch stops on
mixed, incomplete or uncertain results. Every attempt uses a fresh fixture and the native
Build diagnostic budget. A further batch requires another explicit approval.

Rebuild the supervisor/image and run the existing namespace, browser and stack qualification
gates before registering this revision. Registration must carry the protected
`episode_protocol: browser-discrimination.v1` observation from that exact image. Older
registrations deliberately cannot enable these new episode/capture/adapter capabilities.


The 17 December critical pass qualifies the current driver and its full native journey;
see the [exact verification record](../.buildlens-eval/reviews/milestone-c-20261217/critical-verification.json).
The typed direct API probe uses ordinary absolute-form HTTP through the protected broker.
CONNECT tunnels remain denied. Physical-return recovery can close a pending attempt only after
that same execution has a confirmed stop; it never redispatches the original action identity.
