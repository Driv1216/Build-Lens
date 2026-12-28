# December 2026 architecture overhaul

An audit of the whole system, the repairs it led to, and the three stages that were still missing: model
routing (34), the multi-agent experiment (38) and background execution (39). Stage 40, the team and
cloud platform, was left out by owner direction.

**Live models were not run.** The owner deferred that testing. Nothing here claims answer, planning,
coding or review quality from a real provider.

## What changed

| Area | Change | Details |
|---|---|---|
| Security | Stronger secret screening (`secret-screen.v3`), a trusted location for `.env`, an HTTP policy that fails closed, and optional strict pairing for every route | [SECURITY_MODEL.md](SECURITY_MODEL.md) |
| Structure | Ten languages gain syntax-only declarations; evidence is reused across gaps; a run that loses files to a limit is not activated; coverage is reported | [ARCHITECTURE.md](ARCHITECTURE.md), migration `0052` |
| Flow | A symbol reference index with the reasons a use could be missing; the model picks facts by id and BuildLens writes the sentences | [FLOW_TRACING.md](FLOW_TRACING.md), migration `0050` |
| Retrieval | BM25F over identifiers, paths and headings; resumable embedding preparation; passages that carry their path and symbol | [EVALUATION.md](EVALUATION.md), migrations `0048`, `0049` |
| Build | A new editing and context contract, recovery of interrupted applications, and an `applied` state that matches the checkout | [MILESTONE_B_IMPLEMENTATION.md](MILESTONE_B_IMPLEMENTATION.md), migration `0046` |
| Stage 34 | Deterministic routing per task from recorded evidence. Approvals bind the exact route and its cost ceiling | [MODEL_ROUTING.md](MODEL_ROUTING.md), migration `0047` |
| Stage 38 | A harness for three arms at equal budgets: one writer, typed handoffs and at most one revision round | [MULTI_AGENT_EXPERIMENT.md](MULTI_AGENT_EXPERIMENT.md) |
| Stage 39 | A PostgreSQL job queue with leases, fencing and a confirmed onboarding pipeline | [BACKGROUND_JOBS.md](BACKGROUND_JOBS.md), migration `0045` |
| Evaluation | Paired noninferiority estimators that state the smallest difference they can detect; holdout reuse is flagged | [EVALUATION.md](EVALUATION.md) |
| Reviews | Repaired detectors, coverage of unread files, advisory outcomes only | [MILESTONE_G_IMPLEMENTATION.md](MILESTONE_G_IMPLEMENTATION.md) |
| Storage | Verified backup, retention plans and a reviewed delete | [STORAGE.md](STORAGE.md), migration `0053` |
| Interface | React 19 and Vite 8, one design system, named evidence states, and approval sheets that show what is *not* proven | `frontend/src/ui`. The layout was replaced on 27 December: [INTERFACE.md](INTERFACE.md) |

## Research behind the main choices

Most of these papers are recent preprints, and most were read as abstracts. Their settings differ from
BuildLens, so they informed designs; they are not evidence that BuildLens performs the same way.

- **Fuse retrieval methods rather than route between them.** In one [2026 study](https://arxiv.org/pdf/2611.20455),
  much of dense retrieval's lead came from weak BM25 baselines, and a query router did not beat fusion.
  This is why the lexical side was rebuilt first.
- **Use the code graph to expand results, not to rank them.** [Graph diffusion used as a ranking
  vote](https://arxiv.org/pdf/2612.04270) lowered function hit@10 from 71.8% to 62.4%.
- **Call graphs miss edges.** [PyCG](https://arxiv.org/abs/2103.00587) reports about 99% precision and 70%
  recall on its own benchmark. The reference index therefore says why a use could be missing.
- **Keep one writer and include a self-checking single agent as a control.** Parallel agents gained [1 to 5
  points at up to 3.8 times the cost](https://arxiv.org/abs/2611.33893). With [equal token
  budgets](https://arxiv.org/abs/2604.02460), single agents matched or beat multi-agent systems on multi-hop
  reasoning.
- **Mask old observations before summarizing them.** [Masking](https://arxiv.org/abs/2508.21433) halved cost
  and matched model-written summaries on SWE-bench Verified.
- **Choose models per task, without a learned router.** [Twenty-one routers](https://arxiv.org/abs/2606.07587)
  reached similar accuracy, far below the best possible choice. One operator also has too little data
  to train one.
- **A model judge cannot qualify a route.** [Chance correction](https://arxiv.org/abs/2606.19544) lowered
  judge agreement by 33 to 41 points.
- **Reviews favour precision and stay advisory.** Of [31,073 automated review
  comments](https://arxiv.org/abs/2607.03316), 36.4% were accepted.
- **Fence jobs as well as leasing them.** [River](https://riverqueue.com/docs/maintenance-services) and
  [Oban](https://hexdocs.pm/oban/Oban.Lifeline.html) both warn that rescuing a job can run it twice.
- **Make "Request changes" as easy as "Approve".** In [88,787 coding-agent
  tasks](https://arxiv.org/abs/2612.36092), 64% of refusals that included text redirected the approach or
  scope; 5% mentioned danger.
- **Show named evidence states, not confidence meters.** [Visual confidence
  cues](https://consensus.app/papers/details/w:6f82ce24-6c8e-4c05-96cc-f29aeadd8171/?utm_source=claude_desktop)
  increased agreement with incorrect output.

## What was measured

- **Lexical retrieval, 24 cases.** Recall@5 rose from 20.6% to 44.3%, coverage at 32 from 44.4% to 68.1%, and
  MRR from 45.6 to 65.1. The ranking was tuned on these same cases, so this is not a held-out result. The
  default path with the local reranker was not measured.
- **Review detectors, 35 commits of this repository.** Guard findings fell from 46 to 3 and migration findings
  from 12 to 2. The changes are unlabelled, so neither precision nor recall is known.
- **Declaration matching, synthetic cases.** Precision was 1.0 for both matchers; recall was 0.333 for `exact` and
  0.760 for `calibrated`. Both were rejected against the registered bar, and `exact` remains the default.
- **Flow model, 412 files.** Build time went from 26.4 s to 25.2 s with about 13,000 more edges.

## Verification

Run on 24 December 2026 on an Apple Silicon Mac, with PostgreSQL 16 and pgvector 0.8.6.

| Check | Result |
|---|---|
| Backend, Python 3.11 with the laboratory packages | 1,627 passed, 10 skipped; laboratory database provisioning, run separately: 5 passed |
| Backend, Python 3.14 without the laboratory tests | 1,608 passed, 9 skipped; provisioning: 5 passed |
| Skipped tests | Three needed their own database and passed when given one. The other seven need the real virtual machine and were not run |
| Ruff, formatting and mypy | Clean; mypy covered 678 files |
| Migrations | `0053` to `0044` and back gave the same schema both ways, on an empty database |
| Frontend | 307 unit tests, type check, lint and build passed; `npm audit` found nothing |
| Browser, stubbed API | 168 checks passed: every page at 320 and 1280 px, in light and dark, with axe |
| Browser, real API | All 24 pages loaded with strict pairing on. Optional features that were off said so |
| End to end | 952 files of this repository were onboarded into an empty database; the API, search, flows, references, architecture, a separate job worker and a verified backup were then used on them |

The end-to-end run found four faults that the test suites had missed. All are fixed:

- **Slow first searches.** PostgreSQL had no statistics for newly written tables, so a word search took 4.2 s.
  Large publications now refresh the statistics, and the same search took between 0.06 and 0.2 s.
- **The laboratory reranked different text from the product.** Native chunks were scored without their path and
  symbol, so a comparison with the product was not like for like.
- **Endpoints named "GET ?".** When a router is mounted in a loop, the flow list now shows the route's own path,
  as in "GET …/items".
- **Tracebacks for ordinary refusals** in the `flow`, `semantic` and `architecture` commands.

Repeated full runs also showed that the job worker could count a job that had just succeeded as a lost lease.
Stored results were correct; the log line and the totals were not. That is fixed too.

The CI workflow had been invalid since September, so its jobs had never run on later pushes. Once repaired, it
showed that investigations explored identical code in a different order after each snapshot, because ties were
broken by an id containing the snapshot id. Four fresh snapshots now give identical counts and depth. Which of
several equally ranked steps comes first is still arbitrary, only stable.

### Not run

- Any live model or provider, including every arm of the Stage 38 experiment.
- The Build virtual machine and the ARM64 runtime on this source.
- Embedding and reranking with the real local models on this source, and `storage apply` on a real installation.

## Known limits

- **Open security advisories in dependencies.** `pip-audit` still reports `orjson` 3.13.0 (four, no fixed release),
  `pillow` 13.0.0 (one, no fixed release), and `torch` 2.8.0, `transformers` 4.56.2 and `sentence-transformers`
  5.1.1. The last three belong to the optional `embeddings` and `reranking` extras. They are pinned because
  stored vectors depend on them, so upgrading them means testing the models again and rebuilding every
  embedding. BuildLens loads only local model files and never runs code from a model repository. The CI audit
  reports these without failing.
- No model can become `qualified` until live evaluation runs exist, so routing uses operator-chosen models.
- Stage 38's adoption thresholds await owner approval. Its 128 cases per run can detect only large
  differences.
- If delivery to an external service has an unknown result and its connection is then revoked, the target
  stays blocked. There is no command to clear it.
- `storage apply` refuses a plan after any project data changes, so apply it soon after planning.
  `retention_graph.py` pins the schema, so every table, column or foreign-key change must update it.
- Flow runs without a reference index are never reclaimed.
- The reference index is available through the API, CLI and interface, not as a native agent tool.
- The application layer still has the import violations listed in `tests/unit/test_architecture_boundaries.py`.
- `BUILDLENS_API_HOST` and `BUILDLENS_API_PORT` do not set the address the server binds to; pass it to uvicorn.
- No API lists application journals or a candidate's changed paths, so the interface cannot either.

## Upgrading an existing installation

1. Stop the API. Move settings from `backend/.env` to the root `.env`; the first is no longer read.
2. Install the locked dependencies. There are ten new grammar packages: `uv sync --frozen` with your extras, and
   `npm ci` in `frontend`.
3. Run `buildlens db upgrade`. It backs up first, then applies `0045`–`0053`. A development database that was
   stamped with an unfinished copy of one of these migrations must be recreated.
4. For each project, take a new snapshot and rebuild everything, including embeddings, flow evidence and the flow
   model. `buildlens onboard <path> --embeddings` does this in order. Then re-pin traces and prepare Impact again.

What will look different:

- Fewer Builds read "verified", because the state now needs evidence it previously did not ask for.
- Some requests that failed with 422 now return 500 with an incident id, because the fault was in BuildLens.
- Older review evaluation cases are refused with `EVALUATION_PRODUCER_DRIFT` until they are bound again.
- Embedding preparation may take up to 3,600 seconds, instead of 300.
- Jobs, model routing and strict pairing stay off until you turn them on. A routing policy needs a rule for
  every routed task; importing the current settings creates them.
- The flow evaluation needs `npm ci` in `backend/scripts/typescript_oracle`.
