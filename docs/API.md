# HTTP API

All paths below are under `/api/v1`. Mutations use JSON, including `{}` for explicit operations.

| Scope | Endpoints |
|---|---|
| Health | `GET /health` |
| Projects | `GET, POST /projects`; `GET /projects/{project_id}` |
| Snapshots | `POST /projects/{project_id}/snapshots`; `GET .../snapshots/latest`; `GET .../snapshots/{snapshot_id}` |
| Inventory | `GET .../{snapshot_id}/artifacts`; `GET .../{snapshot_id}/changes` |
| Structure | `POST .../{snapshot_id}/structure`; `GET .../structure`; `GET .../structure/status` |
| Structural evidence | `GET .../structure/artifacts`, `/symbols`, `/symbols/{symbol_id}`, `/imports` |
| Structural history | `GET .../structure/runs`; `GET .../structure/runs/{run_id}` |
| Processing | `POST .../{snapshot_id}/processing`; `GET .../processing` |
| Processing evidence | `GET .../processing/artifacts`, `/chunks`, `/chunks/{chunk_id}` |
| Processing history | `GET .../processing/runs`; `GET .../processing/runs/{run_id}` |
| Embeddings | `GET, POST .../{snapshot_id}/embeddings` |
| Embedding history | `GET .../{snapshot_id}/embeddings/runs`; `GET .../embeddings/runs/{run_id}`; `GET .../embeddings/runs/{run_id}/rows` |
| Retrieval | `POST .../{snapshot_id}/search` with explicit `exact`, `lexical`, `semantic`, or `hybrid` mode |
| Context | `POST .../{snapshot_id}/context` with explicit retrieval and ranking policies |
| Ask | `POST .../{snapshot_id}/ask` with a question, optional retrieval/ranking policies, and filters |
| Generation status | `GET /generation` (configuration inspection; no paid call) |
| Reranker status | `GET /reranker` (cache/dependency inspection only; does not load the model) |
| Semantic compatibility | `POST .../{snapshot_id}/semantic-search` |
| Investigations | `GET, POST /projects/{project_id}/investigations`; `GET .../{run}`, `/events`, `/preview`, `/report`, `/evidence/{reference}`; `POST .../{run}/slice`, `/approve`, `/pause`, `/resume`, `/skip`, `/cancel`, `/handoff` |

See [Engineering Planning](ENGINEERING_PLANNING.md) for Plan APIs and
[Investigator](INVESTIGATIONS.md) for request bodies, expected checkpoint versions,
single-use approvals and loopback CLI commands.

Pages accept `limit` and `offset`. Evidence endpoints accept an explicit `run_id` for compatible
retained history. Default chunk access requires fresh, compatible active evidence. Chunk lists
contain metadata; only chunk detail retrieves source content. Responses include structured error
codes: missing parents or run IDs return 404, unavailable current evidence/conflicts return 409,
and infrastructure failures return sanitized 503 responses.

The common search endpoint has no pagination and accepts `top_k` from 1–50. Candidate lists are
fixed at 100 and report bounded counts and truncation. For example:

```sh
curl -sS -X POST "$API/projects/$PROJECT/snapshots/$SNAPSHOT/search" \
  -H 'Content-Type: application/json' \
  -d '{"mode":"exact","query":"Client.get_user","top_k":10}'
curl -sS -X POST "$API/projects/$PROJECT/snapshots/$SNAPSHOT/search" \
  -H 'Content-Type: application/json' \
  -d '{"mode":"lexical","query":"HTTP server","filters":{"language":"python"}}'
curl -sS -X POST "$API/projects/$PROJECT/snapshots/$SNAPSHOT/search" \
  -H 'Content-Type: application/json' \
  -d '{"mode":"semantic","query":"where are users loaded?","top_k":5}'
curl -sS -X POST "$API/projects/$PROJECT/snapshots/$SNAPSHOT/search" \
  -H 'Content-Type: application/json' \
  -d '{"mode":"hybrid","query":"load user","top_k":10}'
curl -sS -X POST "$API/projects/$PROJECT/snapshots/$SNAPSHOT/context" \
  -H 'Content-Type: application/json' \
  -d '{"retrieval_mode":"lexical","ranking_policy":"retrieval_order","query":"load user"}'
```

Context policy is fixed and returned in every response: at most 100 candidates, 32 learned-reranked
candidates, eight seeds, one adjacent part in either direction, 16 final observations, and 32,000
UTF-8 bytes. Sizing covers a versioned canonical JSON evidence projection including the full query,
citation fields, JSON escaping/framing, and complete source. Bytes are not generation tokens;
Ask separately counts its complete provider request and reserves output tokens. `local_cross_encoder` and `retrieval_order` are never
silently substituted.

Snapshots record names, policy outcomes, Git metadata, and exact-byte SHA-256 fingerprints.
They are observations, not filesystem checkpoints or live-disk freshness claims. Git's executable
hooks, filesystem monitor, configured content filters, global/system configuration, and optional
index writes are disabled. Ignore controls use descriptor-relative reads and Git-compatible
matching for root and nested `.gitignore` files. Ignore rules above the registered root are
unavailable; that scope fails closed rather than reading outside it.
