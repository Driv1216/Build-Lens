# Model routing (Stage 34)

Model routing chooses which model handles each kind of task, from rules the operator writes. It is a
fixed calculation: the same request, catalog, policy and evidence always give the same answer. It
never falls back to another model, never learns, and never retries on a different provider.

**No model is qualified.** BuildLens has no held-out comparison of generation models, so every route
is an explicit operator choice labelled `unqualified`. Routing checks eligibility, disclosure and
cost ceilings. It does not measure answer quality.

It is off by default. With `BUILDLENS_MODEL_ROUTING_ENABLED=false` every call uses the existing
settings, and requests, configuration digests and approval digests are the same as before.

## Setting it up

Prepare everything while routing is still off:

```
buildlens models import --from-settings --context local/coder=32768 --server ollama --project <id>
buildlens route policy <id>
```

This catalogues the models configured today and pins them for the project. Prices stay unknown unless
you pass `--prices`. A context window must be given for any model this repository does not already
declare. Then set `BUILDLENS_MODEL_ROUTING_ENABLED=true` and restart.

Routing keeps the same models, but it can refuse a request that might not fit a declared window. The
bound counts one token per UTF-8 byte, so it overstates real use.

A whole catalog can also be imported with `--file`. Every import adds a revision; nothing is edited in
place. A new revision makes every project policy inactive (`POLICY_CATALOG_CHANGED`) until it is
reviewed: `buildlens route rebind <id>` activates the same rules again.

## What is routed

| Task | Routed | Notes |
| --- | --- | --- |
| `semantic_claims`, `flow_explanation`, `planning`, `teaching` | yes | per project |
| `media_vision` | yes | OpenAI or a loopback server; needs `image_input` |
| `ask` | yes | one rule in the catalog, chosen once per process; a change needs a restart |
| `build_edit`, `investigation` | yes | per project, when generation is enabled for that task |
| `review_hypothesis` | not yet | a rule is stored and reported under `inactive_tasks` |

Ask can only use the one model each built-in Ask adapter supports. Another model is
`NOT_CONFIGURED`. If the Ask rule selects nothing, Ask is off; it does not use the settings instead.

Check that the project policy has rules for `build_edit` and `investigation` before using those
features. A missing rule blocks the Build model preview. An investigation records the refusal in
`limits` and can continue with its native tools.

## Policy

```json
{"rules": [{"task": "planning", "allowed": ["local/coder"], "pinned": "local/coder",
            "allow_unqualified": true, "max_usd": null, "require_local": false}]}
```

Set it with `buildlens route set <project> policy.json`. An unqualified model runs only when it is
pinned and `allow_unqualified` is true. Without a pin, the cheapest *qualified* model is chosen, so
today nothing is. `max_usd` limits the ceiling of one request; an unknown price then refuses it.
`require_local` accepts only an operator-attested loopback model.

Each decision keeps every candidate with every reason it was rejected.

## Approvals

A preview chooses the model, stores the decision and adds the route to what the operator confirms.
Execution does not choose again. It answers `409 ROUTE_STALE` with a `reason`, and sends nothing, when
the catalog, policy, endpoint, price window, eligibility or the routing switch changed. Make a new
preview. A refused preview with a stored decision normally returns its ID.

For Build, confirm `agent.pending.request_digest`. It covers the request and any selected route.
A stale route clears the pending request and returns the agent to idle without a model charge.
For investigations, confirm the preview's `digest`. A routed preview also shows the route, its
label and the separate `request_digest` of the bytes alone. If the route goes stale, skip the
pending approval to continue the investigation.
For flow explanations, a routed plan shows `route` with its `label`, and stores it inside the
plan's `contract` so `plan_digest` binds it. A stale route leaves the plan unused and sends
nothing; prepare a new plan to continue.

A provider failure, or a request refused because it holds sensitive content, ends that approval.
Existing bounded retries of the *same* request to the *same* model in semantic generation remain.

## Prices

A price records its source link, the day it was read and an inclusive UTC window. Outside every window
the price is unknown, never extrapolated. BuildLens ships no prices. This example was read on
2026-12-24 from the linked page; check it again before using it.

```json
{"openai/gpt-6-luna": [
  {"tariff": {"revision": "luna-2026-12-24", "input_usd_per_million": "0.10",
              "cached_usd_per_million": "0.01", "output_usd_per_million": "0.50"},
   "cache_write_usd_per_million": "0.125", "max_input_tokens": 272000,
   "effective_from": "2026-12-24", "observed_on": "2026-12-24",
   "source_url": "https://developers.openai.com/api/docs/models/gpt-6-luna"},
  {"tariff": {"revision": "luna-long-2026-12-24", "input_usd_per_million": "0.20",
              "cached_usd_per_million": "0.02", "output_usd_per_million": "0.75"},
   "cache_write_usd_per_million": "0.25",
   "effective_from": "2026-12-24", "observed_on": "2026-12-24",
   "source_url": "https://developers.openai.com/api/docs/models/gpt-6-luna"}
]}
```

The ceiling charges all input at the dearer of the input and cache-write prices. Actual cost is
recorded only when every billed quantity was reported. The adapters do not report cache writes, so
actual cost stays unknown for a model that prices them differently, as here. Ask spending is not in
the routing usage records.

## Local models

The loopback adapter works with the OpenAI-compatible endpoint of Ollama, LM Studio, llama.cpp and
MLX servers, at `http://127.0.0.1:<port>` or `http://[::1]:<port>` only. For a routed model, or when
`BUILDLENS_SEMANTIC_CONTEXT_TOKENS` is set:

- a request that may not fit the window is refused and not sent (`CONTEXT_TOO_SMALL`);
- a reply is not accepted when its prompt count suggests truncation (`LOCAL_CONTEXT_SUSPECT`), it
  names another model (`LOCAL_MODEL_MISMATCH`) or its JSON breaks the schema (`LOCAL_SCHEMA_INVALID`).

The truncation check is a heuristic. Image tokens are bounded when the route is chosen, not measured.

`buildlens models probe <key>` asks the server which models, weights and window it reports. It sends
no project content and proves nothing about where inference runs: a loopback server can forward to a
cloud model. For that reason local-only content goes to a loopback model only after
`buildlens models attest <key> --weights-digest ... --cloud-features-disabled`. BuildLens reports this
as "operator-attested". It ends with any catalog change or `buildlens models revoke`.
Planning, investigations and media apply this rule. Teaching still refuses local-only evidence for
every model.

## Shadow, replay and evidence

- `route set --shadow` also decides each preview under a second policy, without sending anything.
  `route shadow` compares the two.
- `route replay --policy file` re-decides up to 500 retained requests under a proposed policy.
- Both compare eligibility and cost ceilings, **not quality**: no other model was called.
- `route evidence --import-experiment` reads a finished Stage 31 experiment. It accepts only one whose
  two arms varied the generation model for one task. No current experiment design does, so today it
  answers `EVIDENCE_NOT_MODEL_COMPARISON`. Only a complete holdout comparison with a recognised
  estimator can ever qualify a model, and a changed prompt, schema, model or weights makes it stale.

## HTTP API

Under `/api/v1`. Reads, `explain` and `replay` send nothing and work while routing is off. The rest
need the terminal operator token and an enabled router.

| Method and path | Purpose |
| --- | --- |
| `GET`, `POST /models/catalog` | read, or import a revision |
| `POST /models/{key}/attest`, `/models/{key}/probe` | attest or probe a loopback model |
| `POST /models/attestations/{id}/revoke` | withdraw an attestation |
| `GET`, `POST /projects/{id}/routing/policy` | read, or set an active or shadow policy |
| `GET /projects/{id}/routing/shadow`, `POST .../shadow/stop` | shadow comparison |
| `POST /projects/{id}/routing/explain`, `/replay` | decide without sending or storing |
| `GET /projects/{id}/routing/decisions[/{decision}]` | retained decisions and reported usage |
| `GET`, `POST /projects/{id}/routing/evidence` | read, or import quality evidence |
