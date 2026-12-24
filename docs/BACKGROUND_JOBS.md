# Background jobs and the onboarding pipeline (Stage 39)

BuildLens can run its explicit local operations in a separate worker process, and can run all of them
in order as one confirmed pipeline. Nothing starts by itself: a job exists because an operator asked
for it, and a pipeline runs exactly the plan that was confirmed.

## HTTP API

All paths are under `/api/v1`. Errors are `{"detail": {"code": "...", "message": "..."}}`. Timestamps
are ISO 8601 with an offset. `null` means "not known" or "does not apply", never zero.

### `GET /projects/{project}/pipeline` - the readiness ledger

Reads the database only; it does not read the repository, so it cannot say whether files changed since
the snapshot. Always available, also when jobs are disabled.

```jsonc
{
  "contract": "pipeline-ledger.v1",
  "project_id": "uuid",
  "snapshot": {                       // null until the first snapshot
    "id": "uuid", "sequence": 3, "scan_completed_at": "...",
    "scan_status": "complete",        // complete | partial
    "branch": "main", "head_commit": "40 hex", "dirty": false   // each may be null
  },
  "ready": false,                     // every non-optional stage is fresh
  "next_stage": "processing",         // first non-optional stage that needs a run, or null
  "stages": [                         // always these 8, in this order: snapshot, structure, processing,
    {                                 // embeddings, catalog, architecture, flow_evidence, flow
      "stage": "processing",
      "optional": false,              // true only for embeddings
      "state": "stale",               // fresh | stale | missing | blocked
      "run_id": "uuid",               // null when missing
      "outcome": "partial",           // complete | partial | failed | null
      "completed_at": "...",
      "reasons": ["STRUCTURAL_DEPENDENCY_CHANGED"],   // stable codes
      "gaps": {"failed": 2, "skipped": 14},           // non-zero counts only
      "requires": ["structure"],
      "waiting_on": [],               // required stages that are not fresh yet
      "job": {"id": "uuid", "state": "running", "waiting_reason": null}   // unfinished job, or null
    }
  ],
  "jobs_enabled": true,
  "active_group": "uuid"              // unfinished pipeline group, or null
}
```

For the snapshot stage `fresh` means "a usable snapshot exists". `blocked` means the stage cannot run
until something outside the pipeline changes, for example `EMBEDDING_MODEL_UNAVAILABLE`.

### `POST /projects/{project}/pipeline/plan` - what would run

Request: `{"snapshot": "auto", "include_embeddings": false}` (both optional). `auto` reads the repository
(the cost of a snapshot, nothing is stored) and decides between `new` and `keep`. `new` and `keep` skip
that read. Always available.

```jsonc
{
  "contract": "pipeline-plan.v1",
  "project_id": "uuid", "snapshot_id": "uuid",      // the latest snapshot, or null
  "snapshot": "keep",                               // the resolved choice: new | keep
  "include_embeddings": false,
  "digest": "64 hex",                               // confirm this
  "executable": true,                               // false when a required stage is blocked
  "runs": 2,                                        // 0 = nothing to do
  "stages": [
    {"stage": "structure", "action": "skip", "state": "fresh", "reasons": [], "run_id": "uuid"},
    {"stage": "embeddings", "action": "skip", "state": "missing", "reasons": ["NOT_REQUESTED"], "run_id": null}
  ],                                                // action: run | skip | blocked
  "repository": {                                   // null unless the repository was read
    "unchanged": true, "reasons": [],
    "added": 0, "changed": 0, "removed": 0,
    "uncompared": 1,                                // unreadable both times, so not proven unchanged
    "git_changed": false                            // branch, commit or dirty flag moved; informative only
  }
}
```

### `POST /projects/{project}/jobs/pipeline` - run the confirmed plan as jobs

Request: `{"request": "<new uuid>", "digest": "<from the plan>", "snapshot": "keep", "include_embeddings": false}`,
with `snapshot` and `include_embeddings` copied from the plan response. Returns 202
`{"group": "uuid", "jobs": [Job, ...]}`; `group` equals `request`, and `jobs` is empty when nothing had to
run. Repeating the identical request returns the same jobs.

### Jobs

| Method and path (under `/projects/{project}/jobs`) | Result |
|---|---|
| `POST ""` body `JobRequest` | 202 `Job` |
| `GET ""` query `state`, `kind`, `group`, `cursor`, `limit` (1-100, default 50) | `{"items": [Job], "next_cursor": "..." or null}`, newest first |
| `GET /{job}` | `Job` |
| `GET /{job}/events?after=0&limit=200` | `{"items": [JobEvent]}`, oldest first |
| `GET /{job}/stream?after=0` | server-sent events, see below |
| `POST /{job}/cancel` body `{"request": "uuid"}` | `Job` |
| `POST /{job}/retry` body `{"request": "uuid", "fingerprint": "<job.fingerprint>"}` | `Job`; only for `dead` |

```jsonc
// Job
{
  "project_id": "uuid", "id": "uuid", "group": "uuid or null",
  "kind": "content.process",          // snapshot.create structure.analyze content.process embeddings.prepare
                                      // catalog.build architecture.build flow.evidence flow.build
                                      // verification.shard verification.combine
  "job_class": "structural",          // structural | database | local_ml | vm
  "state": "ready",                   // blocked ready running | succeeded dead cancelled dependency_failed
  "waiting_reason": "no_worker",      // dependencies | backoff | no_worker | capacity | queued | null
  "payload": {"kind": "content.process", "snapshot": "uuid", "snapshot_from": null, "expected_inputs": []},
  "fingerprint": "64 hex", "after": ["uuid"], "dependency_policy": "succeeded",
  "attempt": 0, "max_attempts": 3, "cancel_requested": false,
  "result": {"outcome": "completed",  // completed | already_current
             "references": [{"stage": "processing", "id": "uuid"}],
             "run_outcome": "partial", "gaps": {"failed": 2}},   // null until succeeded
  "error_code": null,
  "created_at": "...", "run_at": "...", "started_at": null, "finished_at": null, "expires_at": "..."
}
// JobEvent. kind: submitted claimed progress rescheduled cancel_requested retried settled
{"sequence": 41, "kind": "progress", "attempt": 1, "detail": {"stage": "processing", "step": "running"}, "at": "..."}
```

A running job with `cancel_requested: true` must be shown as "cancelling": it stops at its next database
commit, not immediately. No percentage is reported, because the operations do not expose one.

**Stream.** `text/event-stream`. `event: job-event` with `id:` = sequence and `data:` = `JobEvent`;
`event: job` with `data:` = `Job` first and after each batch of events; comment lines keep it alive. The
server closes the stream after a terminal state, or after 10 minutes. Reconnect with `?after=` or
`Last-Event-ID`.

### `GET /workers`

```jsonc
{"workers": [{"id": "uuid", "classes": ["structural"], "version": "0.1.0", "started_at": "...",
              "seen_at": "...", "draining": false, "live": true}],
 "classes": [{"name": "structural", "capacity": 2, "running": 1, "ready": 0, "live_workers": 1}]}
```

### `GET /projects/{project}/snapshots?cursor=&limit=50`

`{"items": [{"id", "sequence", "scan_completed_at", "scan_status", "branch", "head_commit", "dirty"}],
"next_cursor": "..." or null}`, newest first.

### Error codes

| Status | Codes |
|---|---|
| 404 | `PROJECT_NOT_FOUND`, `SNAPSHOT_NOT_FOUND`, `JOB_NOT_FOUND` |
| 409 | `JOBS_DISABLED`, `JOB_REQUEST_CONFLICT`, `JOB_KIND_NOT_SUBMITTABLE`, `JOB_DEPENDENCY_UNKNOWN`, `JOB_STATE_CONFLICT`, `PIPELINE_PLAN_CHANGED`, `PIPELINE_BLOCKED`, `PIPELINE_ACTIVE`, `SNAPSHOT_REQUIRED`, `SCAN_BUSY` |
| 422 | malformed input |
| 429 | `JOB_LIMIT_REACHED` |

### `POST /projects/{project}/builds/{run}/verification/{session}/batch`

Queues an approved verification session. Needs the same operator authority as `advance`. Body
`{"generation": 3, "request": "<new uuid>"}`; 202 `{"group": "uuid", "state": VerificationSession,
"jobs": [Job]}`. The reservation, the session change and the jobs commit together or not at all.
Repeating the request returns the same batch. These two job kinds cannot be sent to `POST /jobs`.

## Running jobs

Set `BUILDLENS_JOBS_ENABLED=true` for the API and the worker, then keep one worker running:

```
buildlens worker                                   # every configured class
buildlens worker --classes structural,database     # only these
buildlens worker --once                            # do the work that can run now, then exit
```

The API never runs a job itself. With no worker, jobs wait and say `no_worker`. The first SIGTERM or
Ctrl-C stops claiming and gives running jobs `BUILDLENS_JOB_DRAIN_SECONDS`; a second one exits at once.
The worker exits 1 if it had to abandon a job, and refuses to start on a schema mismatch.

```
buildlens onboard PATH [--plan]          # plan, confirm and run in this process; needs no worker
buildlens jobs pipeline PROJECT          # plan, confirm and queue
buildlens jobs list|show|watch|cancel|retry|workers
buildlens jobs submit PROJECT request.json
```

Embeddings run only when asked for. No stage downloads a model or calls a provider.

| Class | Runs at once, over all workers | Kinds |
|---|---|---|
| `structural` | `BUILDLENS_JOB_STRUCTURAL_CAPACITY` (2) | snapshot, structure, content, flow evidence |
| `database` | 2 | catalog, architecture, flow |
| `local_ml` | 1 | embeddings |
| `vm` | 1 | verification; served only when Build and its runtime are configured |

One verification check runs at a time because `vm` has capacity one. A batch therefore survives the API
and frees the request, but it does not finish sooner than running the checks in sequence.

## What happens when something fails

Execution is at least once; publication is at most once. Each attempt holds a lease in database time and
a fence number. Before every commit the attempt proves it still owns the job, in the same transaction, so
a worker that was frozen past its lease cannot publish when it resumes.

| Event | Result |
|---|---|
| Worker killed, stage job | `JOB_LEASE_EXPIRED` after the lease; another attempt runs, 3 in total |
| Worker killed, snapshot job | `dead` with `OUTCOME_UNKNOWN`. Look at the snapshot list, then plan again |
| Worker killed, verification shard | `dead`; the combine job fences it and reports the check unresolved |
| Stage lock held elsewhere | `STAGE_BUSY`; rescheduled without using an attempt |
| Input changed after planning | `dead` with `JOB_INPUT_STALE`. Plan again |
| Attempt longer than its limit | `JOB_TIMEOUT`; rescheduled, and the old attempt cannot publish |
| Job unfinished 24 hours after it was queued | `dead` with `JOB_EXPIRED` |

`retry` gives a dead job one more attempt. Jobs that depended on it stay `dependency_failed`: make a new
plan instead, which skips everything that is already current. Cancelling the combine job of a batch leaves
the session `running`; settle it with the Build `recover` operation.

A worker that is stopped but not killed (SIGSTOP, a suspended laptop) keeps its database locks until it
resumes or its connection drops. Other workers report `STAGE_BUSY` for that stage meanwhile.

## Database commands

```
buildlens db status                       # exits 1 unless the schema matches this version
buildlens db backup [--output-dir DIR]    # default ~/.buildlens/backups
buildlens db upgrade [--yes] [--without-backup]
```

`upgrade` refuses while a worker is live, makes a `pg_dump` custom-format backup, verifies it, then migrates.
It cannot see a running API: stop it yourself. Verification means that every table is listed and the
archive reads to its end; it does not restore the backup. Backups have mode 0600 and a JSON manifest with
the SHA-256, the schema revision and the BuildLens directories the backup does not contain.

To restore, create an empty database and run `pg_restore --no-owner --dbname URL FILE`. If the client tools
are newer than the server, `pg_restore` may report that `transaction_timeout` is unknown; that one error is
harmless.

`buildlens doctor` exits 1 on a schema mismatch. The API starts anyway and logs a warning.
