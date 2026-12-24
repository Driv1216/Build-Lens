# Configuration

Settings are environment variables. `backend/src/buildlens/core/config.py` defines them, and
`.env.example` is a commented starting point.

## Where values come from

1. The process environment.
2. One environment file, for anything the process environment does not set:
   - the file named by `BUILDLENS_ENV_FILE`, an absolute path (`~` is allowed). A missing file is an
     error, and an empty value turns file loading off;
   - otherwise `.env` at the root of the BuildLens checkout the running code belongs to, including a
     copy installed from that checkout by `uv sync`. A copy installed from a wheel has no checkout and
     needs `BUILDLENS_ENV_FILE` or process variables.

**The current directory is never consulted.** BuildLens runs around repositories it does not trust,
and a checked-in `.env` could otherwise redirect the database or a provider, or switch on external
writes. Earlier versions read `.env` and `../.env` from the current directory. A `.env` at the
checkout root keeps working from every directory; one in `backend/` no longer loads, so move it or
name it in `BUILDLENS_ENV_FILE`.

Only `BUILDLENS_ENV_FILE` from the process environment counts; the same line inside a file is ignored.

## Checks

- Numbers must be finite and inside the listed range.
- `BUILDLENS_API_HOST` must be a loopback address. It does not bind the server: `uvicorn --host` does,
  so keep that on `127.0.0.1`.
- A `BUILDLENS_*` name nothing reads is reported once as a warning on standard error, with the closest
  setting when there is one. It has no effect, and it does not stop BuildLens.
- Validation errors name the setting and the rule, not the value, which may be a credential.

## Internal errors

An unexpected failure answers `500` with code `INTERNAL_ERROR` and an `incident_id`. The server writes
one JSON line with that identifier to the `buildlens.incidents` logger (standard error by default). The
line has the error type, the route template and code locations. It has no message, request body, value
or source text.

| Code | Status | Meaning |
| --- | --- | --- |
| `DATABASE_BUSY` | 503 | No free connection, a lock wait limit, or a deadlock. Try again. |
| `DATABASE_TIMEOUT` | 504 | One statement passed its limit. Logged. |
| `DATABASE_SCHEMA_MISMATCH` | 503 | A table or column is missing. Run `buildlens db status`. Logged. |
| `PERSISTENCE_UNAVAILABLE` | 503 | PostgreSQL could not be reached. |

## Adding a setting

Add the field to `Settings` with a bound for every number, then add its line to `.env.example` and its
row below. `tests/unit/test_configuration_reference.py` compares all three and prints the exact line
and row to add when they differ.

## Settings

### Core

| Variable | Default | Values | Purpose |
| --- | --- | --- | --- |
| `BUILDLENS_DATABASE_URL` | required | - | PostgreSQL URL (`postgresql+psycopg://`). URL-encode the password. |
| `BUILDLENS_ENVIRONMENT` | `development` | - | Label shown by `/health` and `doctor`. `test` or `testing` also permits the synthetic secret store. |
| `BUILDLENS_API_HOST` | `127.0.0.1` | - | Must be a loopback address. The listening address itself is set by the `uvicorn` flags. |
| `BUILDLENS_API_PORT` | `8000` | 1 to 65535 | Recorded only. The listening port itself is set by the `uvicorn` flags. |
| `BUILDLENS_API_PAIRING_REQUIRED` | `false` | true, false | Strict mode: require the operator bearer or a paired browser on every route except health, pairing and the OAuth callback. Needs `BUILDLENS_BUILD_OPERATOR_TOKEN`. |

### Database connections

Ceilings against stuck work for the main engine. A URL option or a store's own `SET LOCAL` wins.

| Variable | Default | Values | Purpose |
| --- | --- | --- | --- |
| `BUILDLENS_DATABASE_POOL_SIZE` | `10` | 1 to 200 | Connections kept open by one process. |
| `BUILDLENS_DATABASE_POOL_OVERFLOW` | `30` | 0 to 200 | Extra connections opened under load. Pool plus overflow should stay below PostgreSQL `max_connections`. |
| `BUILDLENS_DATABASE_POOL_TIMEOUT_SECONDS` | `10` | over 0 to 600 | Wait for a free connection before answering `DATABASE_BUSY`. |
| `BUILDLENS_DATABASE_CONNECT_TIMEOUT_SECONDS` | `5` | 1 to 120 | Wait for the server to accept a connection. |
| `BUILDLENS_DATABASE_LOCK_TIMEOUT_SECONDS` | `60` | over 0 to 3600 | Wait for a row or table lock before answering `DATABASE_BUSY`. |
| `BUILDLENS_DATABASE_STATEMENT_TIMEOUT_SECONDS` | `900` | over 0 to 86400 | Longest single SQL statement. |
| `BUILDLENS_DATABASE_IDLE_TRANSACTION_TIMEOUT_SECONDS` | `900` | over 0 to 86400 | Longest time a transaction may sit idle before PostgreSQL ends it. Must exceed the longest computation done inside one. |

### Repository snapshots

Scans are synchronous. Fingerprints read file bytes to detect change.

| Variable | Default | Values | Purpose |
| --- | --- | --- | --- |
| `BUILDLENS_SCAN_MAX_ENTRIES` | `100000` | 1 to 10000000 | Files and directories one scan may visit. |
| `BUILDLENS_SCAN_MAX_DEPTH` | `64` | 1 to 1024 | Directory depth one scan may reach. |
| `BUILDLENS_SCAN_TIMEOUT_SECONDS` | `60` | 1 to 3600 | Time limit for one scan. |
| `BUILDLENS_SCAN_GIT_TIMEOUT_SECONDS` | `10` | 1 to 600 | Time limit for each read-only Git command. |
| `BUILDLENS_FINGERPRINT_MAX_FILE_BYTES` | `67108864` | 1 to 17179869184 | Largest file that is fingerprinted. |
| `BUILDLENS_FINGERPRINT_MAX_TOTAL_BYTES` | `1073741824` | 1 to 1099511627776 | Bytes fingerprinted in one snapshot. |
| `BUILDLENS_FINGERPRINT_FILE_TIMEOUT_SECONDS` | `10` | over 0 to 3600 | Time limit for one file. |
| `BUILDLENS_FINGERPRINT_OVERALL_TIMEOUT_SECONDS` | `120` | over 0 to 3600 | Time limit for all fingerprints of one snapshot. |

### Structure and processing

| Variable | Default | Values | Purpose |
| --- | --- | --- | --- |
| `BUILDLENS_STRUCTURE_MAX_SOURCE_BYTES` | `1048576` | 1 to 67108864 | Largest source file that is parsed. |
| `BUILDLENS_STRUCTURE_MAX_TOTAL_BYTES` | `67108864` | 1 to 17179869184 | Source bytes parsed in one run. |
| `BUILDLENS_STRUCTURE_MAX_ARTIFACTS` | `5000` | 1 to 1000000 | Files parsed in one run. |
| `BUILDLENS_STRUCTURE_ARTIFACT_TIMEOUT_SECONDS` | `3` | over 0 to 3600 | Time limit for parsing one file in the worker. |
| `BUILDLENS_STRUCTURE_OVERALL_TIMEOUT_SECONDS` | `60` | over 0 to 3600 | Time limit for the parsing work of one run. |
| `BUILDLENS_PROCESSING_MAX_SOURCE_BYTES` | `1048576` | 1 to 67108864 | Largest file that is chunked. |
| `BUILDLENS_PROCESSING_MAX_TOTAL_BYTES` | `67108864` | 1 to 17179869184 | Bytes chunked in one run. |
| `BUILDLENS_PROCESSING_MAX_ARTIFACTS` | `5000` | 1 to 1000000 | Files chunked in one run. |
| `BUILDLENS_PROCESSING_MAX_CHUNKS_PER_ARTIFACT` | `1024` | 1 to 1000000 | Chunks kept for one file. May not exceed the run limit. |
| `BUILDLENS_PROCESSING_MAX_CHUNKS` | `20000` | 1 to 10000000 | Chunks kept for one run. |
| `BUILDLENS_PROCESSING_OVERALL_TIMEOUT_SECONDS` | `60` | over 0 to 3600 | Time limit for one processing run. |

### Embeddings and retrieval

The model is downloaded only by `buildlens embeddings download-model`.

| Variable | Default | Values | Purpose |
| --- | --- | --- | --- |
| `BUILDLENS_EMBEDDINGS_MODEL_REVISION` | `1110a243fdf4706b3f48f1d95db1a4f5529b4d41` | - | Full commit SHA of the pinned embedding model. |
| `BUILDLENS_EMBEDDINGS_CACHE_DIR` | `~/.cache/buildlens/embeddings` | - | Where the model is stored. |
| `BUILDLENS_EMBEDDINGS_MAX_CHUNKS` | `20000` | 1 to 10000000 | Chunks one preparation may cover. |
| `BUILDLENS_EMBEDDINGS_MAX_SOURCE_BYTES` | `67108864` | 1 to 17179869184 | Chunk text one preparation may cover. |
| `BUILDLENS_EMBEDDINGS_CONTENT_PAGE_SIZE` | `128` | 1 to 10000 | Chunks read from the database at a time. |
| `BUILDLENS_EMBEDDINGS_WINDOW_BATCH_SIZE` | `16` | 1 to 1024 | Token windows sent to the model at a time. |
| `BUILDLENS_EMBEDDINGS_MAX_WINDOWS_PER_CHUNK` | `32` | 1 to 10000 | Token windows one chunk may need. May not exceed the total. |
| `BUILDLENS_EMBEDDINGS_MAX_WINDOWS` | `100000` | 1 to 100000000 | Token windows one preparation may need. |
| `BUILDLENS_EMBEDDINGS_MAX_COLLECTION_BYTES` | `67108864` | 1 to 17179869184 | Vector bytes one preparation may hold. |
| `BUILDLENS_EMBEDDINGS_WORKER_MAX_RSS_BYTES` | `2147483648` | 1 to 274877906944 | Memory limit of the model process. |
| `BUILDLENS_EMBEDDINGS_MODEL_LOAD_TIMEOUT_SECONDS` | `60` | over 0 to 3600 | Time limit for loading the model. |
| `BUILDLENS_EMBEDDINGS_BATCH_TIMEOUT_SECONDS` | `30` | over 0 to 3600 | Time limit for one batch; the progress limit of a preparation. |
| `BUILDLENS_EMBEDDINGS_PREPARATION_TIMEOUT_SECONDS` | `3600` | over 0 to 604800 | Time limit for one preparation attempt. Finished vectors are kept. |
| `BUILDLENS_EMBEDDINGS_SEARCH_TIMEOUT_SECONDS` | `15` | over 0 to 3600 | Time limit for one search. |
| `BUILDLENS_RETRIEVAL_POLICY` | `stage8.retrieval.v2` | stage8.retrieval.v1, stage8.retrieval.v2 | Ranking used when a request names none: v2 is BM25F, v1 the original all-word match. |

### Reranking and context

The model is downloaded only by `buildlens reranking download-model`.

| Variable | Default | Values | Purpose |
| --- | --- | --- | --- |
| `BUILDLENS_RERANKER_MODEL_REVISION` | `233902d25c440f23af6f7d6e94d2946bac0bee0a` | - | Full commit SHA of the pinned cross-encoder. |
| `BUILDLENS_RERANKER_CACHE_DIR` | `~/.cache/buildlens/reranking` | - | Where the model is stored. |
| `BUILDLENS_RERANKER_BATCH_SIZE` | `8` | 1 to 1024 | Question and passage pairs scored at a time. |
| `BUILDLENS_RERANKER_WORKER_MAX_RSS_BYTES` | `2147483648` | 1 to 274877906944 | Memory limit of the model process. |
| `BUILDLENS_RERANKER_MODEL_LOAD_TIMEOUT_SECONDS` | `60` | over 0 to 3600 | Time limit for loading the model. |
| `BUILDLENS_RERANKER_INFERENCE_TIMEOUT_SECONDS` | `45` | over 0 to 3600 | Time limit for scoring one request. |
| `BUILDLENS_CONTEXT_REQUEST_TIMEOUT_SECONDS` | `120` | over 0 to 3600 | Time limit for building one evidence package. |
| `BUILDLENS_CONTEXT_MAX_SOURCE_BYTES` | `2097152` | 1 to 268435456 | Source bytes one package may read. |
| `BUILDLENS_CONTEXT_MAX_RESPONSE_BYTES` | `4194304` | 1 to 268435456 | Largest context response. |
| `BUILDLENS_CONTEXT_MAX_BYTES` | `32000` | 1 to 16777216 | Largest evidence package. May not exceed the response limit. |
| `BUILDLENS_CONTEXT_MAX_ITEMS` | `16` | 1 to 1000 | Evidence items in one package. |

### Ask

When enabled, the question and screened evidence are sent to the selected provider.

| Variable | Default | Values | Purpose |
| --- | --- | --- | --- |
| `BUILDLENS_ASK_ENABLED` | `false` | true, false | Allow Ask requests. |
| `BUILDLENS_GENERATION_PROVIDER` | `gemini` | gemini, openai | Provider that answers Ask. There is no fallback. |
| `BUILDLENS_GEMINI_API_KEY` | - | - | Gemini API key. Secret. |
| `BUILDLENS_OPENAI_API_KEY` | - | - | OpenAI API key. Secret. |

### Semantic generation

Every run executes a confirmed plan. See `docs/SEMANTIC_MODEL.md`.

| Variable | Default | Values | Purpose |
| --- | --- | --- | --- |
| `BUILDLENS_SEMANTIC_GENERATION_ENABLED` | `false` | true, false | Allow confirmed semantic generation plans to run. |
| `BUILDLENS_SEMANTIC_PROVIDER` | `local` | local, gemini, openai | Provider for semantic, planning, investigation, knowledge and Build generation. `local` is a loopback server. |
| `BUILDLENS_SEMANTIC_MODEL` | - | - | Model name. The provider's built-in default is used when unset. |
| `BUILDLENS_SEMANTIC_BASE_URL` | - | - | Address of the loopback generation server. |
| `BUILDLENS_SEMANTIC_CONTEXT_TOKENS` | - | 512 to 10000000 | Context window the loopback server really serves. Requests that may not fit are refused, and truncated, wrong-model or schema-invalid replies are not accepted. |
| `BUILDLENS_SEMANTIC_INLINE_SCHEMA` | `true` | true, false | Inline JSON schema references for Gemini. |
| `BUILDLENS_SEMANTIC_MAX_OUTPUT_TOKENS` | `2048` | 1 to 1000000 | Output tokens for one request. |
| `BUILDLENS_SEMANTIC_REQUEST_BYTE_CEILING` | `64000` | 1 to 67108864 | Largest request a plan may send. |
| `BUILDLENS_SEMANTIC_MAX_OUTBOUND_REQUESTS` | `10` | 1 to 10000 | Requests one plan may send. |
| `BUILDLENS_SEMANTIC_MAX_ATTEMPTS_PER_ENTITY` | `2` | 1 to 100 | Attempts for one entity. |
| `BUILDLENS_SEMANTIC_MAX_CONSECUTIVE_PROVIDER_FAILURES` | `2` | 1 to 1000 | Provider failures in a row that stop a run. |
| `BUILDLENS_SEMANTIC_DEADLINE_SECONDS` | `300` | over 0 to 86400 | Time limit for one run. |
| `BUILDLENS_SEMANTIC_PLAN_TTL_SECONDS` | `1800` | over 0 to 604800 | How long a plan can be confirmed. |
| `BUILDLENS_SEMANTIC_REQUEST_TIMEOUT_SECONDS` | `60` | over 0 to 3600 | Time limit for one request. |
| `BUILDLENS_SEMANTIC_RETAIN_REJECTED_OUTPUT` | `false` | true, false | Store model output that failed validation, for diagnosis. |
| `BUILDLENS_MODEL_ROUTING_ENABLED` | `false` | true, false | Per-task model routing. Prepare it with `buildlens models import`; see `docs/MODEL_ROUTING.md`. |

### Tools, investigations and plans

| Variable | Default | Values | Purpose |
| --- | --- | --- | --- |
| `BUILDLENS_TOOL_MAX_CONCURRENCY` | `4` | 1 to 256 | Native tool calls that may run at once. |
| `BUILDLENS_TOOL_MAX_RESULT_BYTES` | `65536` | 1 to 16777216 | Largest result of one tool call. |
| `BUILDLENS_INVESTIGATION_GENERATION_ENABLED` | `false` | true, false | Allow model calls in investigations. |
| `BUILDLENS_PLAN_GENERATION_ENABLED` | `false` | true, false | Allow model calls when drafting engineering plans. |
| `BUILDLENS_PLAN_MAX_INVOCATIONS` | `24` | 1 to 10000 | Tool calls while preparing one plan. |
| `BUILDLENS_PLAN_MAX_PROJECTED_BYTES` | `524288` | 1 to 268435456 | Tool result bytes kept while preparing one plan. |
| `BUILDLENS_PLAN_MAX_SOURCE_BYTES` | `8388608` | 1 to 1073741824 | Source bytes read while preparing one plan. |
| `BUILDLENS_PLAN_MAX_EVIDENCE_BYTES` | `49152` | 1 to 67108864 | Evidence bytes in one planning request. |
| `BUILDLENS_PLAN_MAX_REVISION_BYTES` | `262144` | 1 to 67108864 | Largest stored plan revision. |
| `BUILDLENS_PLAN_MAX_INPUT_TOKENS` | `12000` | 1 to 10000000 | Input tokens in one planning request. |
| `BUILDLENS_PLAN_MAX_REQUEST_BYTES` | `65536` | 1 to 67108864 | Largest planning request sent to a model. |
| `BUILDLENS_PLAN_MAX_OUTPUT_TOKENS` | `6000` | 1 to 1000000 | Output tokens for one planning request. |
| `BUILDLENS_PLAN_MAX_CONCURRENCY` | `2` | 1 to 256 | Plan operations that may run at once. |
| `BUILDLENS_PLAN_TIMEOUT_SECONDS` | `120` | over 0 to 3600 | Time limit for one plan operation. |
| `BUILDLENS_PLAN_DECISION_TTL_SECONDS` | `1800` | over 0 to 604800 | How long a preview or approval stays valid. |

### Knowledge, media and observability

Trace export needs every LangSmith setting and the project in the allow list.

| Variable | Default | Values | Purpose |
| --- | --- | --- | --- |
| `BUILDLENS_KNOWLEDGE_ENABLED` | `false` | true, false | Project memory and learning traces. |
| `BUILDLENS_KNOWLEDGE_GENERATION_ENABLED` | `false` | true, false | Allow model calls in knowledge features. |
| `BUILDLENS_MEDIA_DECODER_IMAGE` | - | - | Pinned container image that decodes uploaded media. |
| `BUILDLENS_MEDIA_ENCODER_PATH` | - | - | Absolute directory of a downloaded Qwen3-VL embedding model for media search. Text search is used when unset. |
| `BUILDLENS_MEDIA_VISION_MODEL` | - | - | Vision model used for media questions. |
| `BUILDLENS_OBSERVABILITY_ENABLED` | `false` | true, false | Record native traces of project operations. |
| `BUILDLENS_TRACE_MAX_RECORDS_PER_PROJECT` | `10000` | 100 to 1000000 | Trace records kept for each project. |
| `BUILDLENS_TRACE_TARIFFS` | `{}` | - | JSON object of model prices used to estimate cost. |
| `BUILDLENS_LANGSMITH_EXPORT_ENABLED` | `false` | true, false | Allow reviewed trace metadata to be exported to LangSmith. |
| `BUILDLENS_LANGSMITH_METADATA_PROJECTS` | `[]` | - | JSON list of project identifiers whose metadata may be exported. |
| `BUILDLENS_LANGSMITH_API_KEY` | - | - | LangSmith API key. Secret. |
| `BUILDLENS_LANGSMITH_REGION` | `us` | us, eu | LangSmith data region. |
| `BUILDLENS_LANGSMITH_WORKSPACE` | - | - | LangSmith workspace UUID. |
| `BUILDLENS_LANGSMITH_PROJECT` | - | - | LangSmith project name. |
| `BUILDLENS_EVALUATION_ARCHIVE_ROOT` | - | - | Directory of evaluation fixtures and archives. |

### Build

Off until enabled and given an operator token and both directories.

| Variable | Default | Values | Purpose |
| --- | --- | --- | --- |
| `BUILDLENS_BUILD_ENABLED` | `false` | true, false | Controlled code changes in an isolated workspace. |
| `BUILDLENS_BUILD_GENERATION_ENABLED` | `false` | true, false | Allow model calls while building. |
| `BUILDLENS_BUILD_OPERATOR_TOKEN` | - | - | Operator credential, at least 32 characters. Secret. |
| `BUILDLENS_BUILD_WORKSPACE_ROOT` | - | - | Directory of isolated workspaces and checkpoints. |
| `BUILDLENS_BUILD_RUNTIME_ROOT` | - | - | Directory of qualified VM images, jobs and receipt keys. |
| `BUILDLENS_BUILD_BUDGET_CEILING` | `{"profile":"standard","work":{"model_admissions":12,"model_tokens":120000,"edit_batches":12,"diagnostic_jobs":10,"verification_jobs":16,"active_seconds":2700,"repair_attempts_per_failure":3,"source_bytes":67108864,"graph_pages":128,"output_bytes":4194304},"vm":{"vcpus":2,"memory_mib":4096,"writable_disk_mib":16384}}` | - | JSON object: the most work any Build may be approved for. |
| `BUILDLENS_BUILD_WORKSPACE_QUOTA_BYTES` | `2147483648` | 67108864 to 68719476736 | Disk space for the stored checkpoints of one Build. |
| `BUILDLENS_BUILD_MAX_OUTPUT_TOKENS` | `2048` | 256 to 8192 | Output tokens for one model step. |
| `BUILDLENS_BUILD_DECISION_TTL_SECONDS` | `600` | 30 to 3600 | How long a prepared step can be approved. |
| `BUILDLENS_BUILD_CONTEXT_SOURCE_BYTES` | `1048576` | 1024 to 16777216 | Source bytes added to the model context in one round. |
| `BUILDLENS_BUILD_OPERATION_TIMEOUT_SECONDS` | `60` | 5 to 600 | Time limit for one Build operation. |
| `BUILDLENS_BUILD_MODEL_TIMEOUT_SECONDS` | `120` | 5 to 1800 | Time limit for one model step. |
| `BUILDLENS_BUILD_VERIFICATION_TIMEOUT_SECONDS` | `360` | 5 to 7200 | Time limit for one synchronous verification check, including VM boots. A check that declares more is refused. |

### Durable agent runtime

Needs a separate database role. See `docs/RUNTIME_OPERATOR_GUIDE.md`.

| Variable | Default | Values | Purpose |
| --- | --- | --- | --- |
| `BUILDLENS_RUNTIME_ENABLED` | `false` | true, false | Durable, resumable workflows. |
| `BUILDLENS_RUNTIME_DATABASE_URL` | - | - | URL of the checkpoint role: the same database, a different user. Secret. |
| `BUILDLENS_RUNTIME_INSTALLATION_THREADS` | `128` | 1 to 1024 | Workflows kept in total. |
| `BUILDLENS_RUNTIME_PROJECT_THREADS` | `32` | 1 to 128 | Workflows kept for each project. |
| `BUILDLENS_RUNTIME_INSTALLATION_CHECKPOINT_BYTES` | `4294967296` | 33554432 to 1099511627776 | Checkpoint storage in total. |
| `BUILDLENS_RUNTIME_PROJECT_CHECKPOINT_BYTES` | `1073741824` | 33554432 to 1099511627776 | Checkpoint storage for each project. |
| `BUILDLENS_RUNTIME_INVOCATION_SECONDS` | `150` | 10 to 180 | Time limit for one workflow step. |
| `BUILDLENS_RUNTIME_TERMINAL_HISTORY_DAYS` | `7` | 1 to 90 | Days finished workflows are kept. |

### Background jobs

Queued work runs only while `buildlens worker` runs. See `docs/BACKGROUND_JOBS.md`.

| Variable | Default | Values | Purpose |
| --- | --- | --- | --- |
| `BUILDLENS_JOBS_ENABLED` | `false` | true, false | Allow work to be queued. |
| `BUILDLENS_JOB_LEASE_SECONDS` | `30` | 5 to 600 | How long a worker owns a job without a heartbeat. At least two heartbeats. |
| `BUILDLENS_JOB_HEARTBEAT_SECONDS` | `10` | 0.5 to 200 | Time between heartbeats. |
| `BUILDLENS_JOB_POLL_SECONDS` | `1` | 0.05 to 60 | Time between checks for new work. |
| `BUILDLENS_JOB_DRAIN_SECONDS` | `30` | 0 to 600 | Time a stopping worker gives its running jobs. |
| `BUILDLENS_JOB_STRUCTURAL_CAPACITY` | `2` | 1 to 8 | Structural jobs one worker may run at once. |
| `BUILDLENS_JOB_MAX_PENDING_PER_PROJECT` | `200` | 1 to 10000 | Unfinished jobs one project may have. |

### External integrations, skills and reviews

Every control is off by default and none enables another. Writes, CI and publication need connections; CI also needs writes.

| Variable | Default | Values | Purpose |
| --- | --- | --- | --- |
| `BUILDLENS_EXTERNAL_CONNECTIONS_ENABLED` | `false` | true, false | Connections to external services. |
| `BUILDLENS_EXTERNAL_WRITES_ENABLED` | `false` | true, false | Confirmed writes through a connection. |
| `BUILDLENS_EXTERNAL_CI_ENABLED` | `false` | true, false | Starting and rerunning CI. Also needs external writes. |
| `BUILDLENS_EXTERNAL_REVIEW_PUBLICATION_ENABLED` | `false` | true, false | Publishing reviews to a pull request. |
| `BUILDLENS_EXTERNAL_SECRET_STORE` | `macos_keychain` | macos_keychain, test | Where connection credentials are kept. `test` works only in test environments. |
| `BUILDLENS_EXTERNAL_TERMINAL_CONFIRMATION_SECONDS` | `600` | 60 to 3600 | How long a terminal confirmation stays valid. |
| `BUILDLENS_EXTERNAL_OAUTH_CALLBACK_BASE` | `http://127.0.0.1:8000` | - | Loopback origin a provider redirects to. |
| `BUILDLENS_SKILLS_ENABLED` | `false` | true, false | The skills workspace: discovery, built-in procedures and native runs. |
| `BUILDLENS_SKILL_IMPORTS_ENABLED` | `false` | true, false | Importing skills. Needs the skills workspace. |
| `BUILDLENS_SKILL_ARTIFACT_ROOT` | `~/.buildlens/skills/quarantine` | - | Directory where imported skills are quarantined. |
| `BUILDLENS_REVIEWS_ENABLED` | `false` | true, false | Local semantic reviews and project policies. |
| `BUILDLENS_REVIEW_MATCHER_MODE` | `exact` | exact, calibrated | How changed code is paired: exact matches only, or also the calibrated scorer for edited moves. |

### Framework laboratory

Experiments only. See `docs/FRAMEWORK_LAB.md`.

| Variable | Default | Values | Purpose |
| --- | --- | --- | --- |
| `BUILDLENS_LAB_ROOT` | - | - | Directory of lab state. Defaults to `.buildlens-eval/lab` in the checkout. |
| `BUILDLENS_LAB_DATABASE_URL` | - | - | URL of the separate lab database. Secret. |
| `BUILDLENS_LAB_GENERATION_ENABLED` | `false` | true, false | Allow model calls in lab runs. |
| `BUILDLENS_LAB_ALLOW_ROOT_DEVICE_RENUMBERING` | `false` | true, false | Accept a changed device number for a lab root, as after some remounts. |
| `BUILDLENS_LAB_BUILD_TIMEOUT_SECONDS` | `900` | over 0 to 86400 | Time limit for building one index. |
| `BUILDLENS_LAB_QUERY_TIMEOUT_SECONDS` | `120` | over 0 to 3600 | Time limit for one lab query. |
| `BUILDLENS_LAB_WORKER_MAX_RSS_BYTES` | `3221225472` | 1 to 274877906944 | Memory limit of one framework worker. |
| `BUILDLENS_LAB_MAX_INDEX_DOCUMENTS` | `50000` | 1 to 10000000 | Documents in one index. |
| `BUILDLENS_LAB_MAX_INDEX_BYTES` | `268435456` | 1 to 68719476736 | Bytes in one index. |
