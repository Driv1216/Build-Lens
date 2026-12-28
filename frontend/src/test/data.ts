/** One small invented repository, used by every stub. Types keep it in step with the API modules. */
import type { Chat, ChatSummary } from '../api/chats'
import type { BuildRun, ObligationView, OperatorSession } from '../api/build'
import type { AskResponse, GenerationStatus } from '../api/ask'
import type { ContextEvidence, ContextResponse, EmbeddingStatus, RerankerStatus, RetrievalHit, RetrievalResponse } from '../api/embeddings'
import type { ApiBranch, ApiView, ArchEdge, ArchitectureStatus, ArchNode, Cycles, Dependencies, DiagnosticPage, Matrix, Neighbourhood, NodeDetail, Overview, RuleResults, Tree, ViewName, ViewResult } from '../api/architecture'
import type { EntryPage, FlowStatus, FlowTrace, TraceHop, TraceStep } from '../api/flow'
import type { Investigation, ReportInspection } from '../api/investigations'
import type { Boundaries, CaseRecord, IndexManifest, LabItem, LabResult, LabStatus, LabStep, LoaderReport, Scores, StoredExperiment } from '../api/lab'
import type { ImpactReport, ImpactVerification, SavedImpact } from '../api/impact'
import type { Job, Ledger, LedgerStage, PipelinePlan, PipelineStageId, SnapshotSummary } from '../api/jobs'
import type { PlanContent, PlanState, PlanSummary, Receipt, Retained, RevisionSummary } from '../api/planning'
import type { Project } from '../api/projects'
import type { CatalogStatus, Entity, EntityDetail, EntityPage, Entry } from '../api/semantic'
import type { Snapshot } from '../api/snapshots'

export const PROJECT = '11111111-1111-4111-8111-111111111111'
export const OTHER = '22222222-2222-4222-8222-222222222222'
export const RUN = '55555555-5555-4555-8555-555555555555'
export const PLAN = '66666666-6666-4666-8666-666666666666'
export const ENTITY = 'symbol:orders-create'
export const ENTRY = 'entry:http:POST:/api/orders?dry=1&x#1'
const at = '2026-12-20T09:30:00Z'

export const project: Project = { id: PROJECT, name: 'Orders service', root_path: '/work/orders-service', created_at: at, updated_at: at }
export const otherProject: Project = { id: OTHER, name: 'Billing', root_path: '/work/billing', created_at: at, updated_at: at }

export const snapshot: Snapshot = {
  id: '33333333-3333-4333-8333-333333333333', project_id: PROJECT, canonical_root: '/work/orders-service', scan_started_at: at, scan_completed_at: at,
  scan_status: 'complete', policy_version: 'inventory.v1', sequence: 12, predecessor_id: '44444444-4444-4444-8444-444444444444', content_manifest: 'a'.repeat(64),
  fingerprint_coverage: { eligible_files: 214, fingerprinted_files: 214, unavailable_files: 0, not_eligible_files: 3, bytes_consumed: 910_233, complete: true },
  eligibility_provenance: null, comparison_contract: 'compare.v1',
  git_metadata: { state: 'available', repository_root: '/work/orders-service', project_prefix: '', branch: 'main', head_commit: '4d1c7e90aa31', dirty: false, observed_at: at },
  summary: { observed_by_kind: { file: 230 }, included_regular_files: 217, excluded_regular_files: 13, pruned_directories: 2, included_bytes: 912_000, language_counts: { Python: 160, TypeScript: 57 }, tag_counts: {}, exclusion_reason_counts: { ignored: 13 }, warning_count: 0 },
  warnings: [],
}
export const earlier: Snapshot = { ...snapshot, id: '44444444-4444-4444-8444-444444444444', sequence: 11, predecessor_id: null, scan_completed_at: '2026-12-18T16:05:00Z', git_metadata: { ...snapshot.git_metadata, head_commit: '91be0c2f7d10' } }
const summary = (value: Snapshot): SnapshotSummary => ({ id: value.id, sequence: value.sequence, scan_completed_at: value.scan_completed_at, scan_status: value.scan_status, branch: value.git_metadata.branch, head_commit: value.git_metadata.head_commit, dirty: value.git_metadata.dirty })
export const snapshotSummary = summary(snapshot)
export const earlierSummary = summary(earlier)

const REQUIRES: Record<PipelineStageId, PipelineStageId[]> = {
  snapshot: [], structure: ['snapshot'], processing: ['structure'], embeddings: ['processing'], catalog: ['processing'],
  architecture: ['catalog'], flow_evidence: ['processing'], flow: ['architecture', 'flow_evidence'],
}
export const stage = (id: PipelineStageId, over: Partial<LedgerStage> = {}): LedgerStage => ({
  stage: id, optional: id === 'embeddings', state: 'fresh', run_id: `run-${id}`, outcome: 'complete', completed_at: at,
  reasons: [], gaps: {}, requires: REQUIRES[id], waiting_on: [], job: null, ...over,
})
export const stages = (over: Partial<Record<PipelineStageId, Partial<LedgerStage>>> = {}): LedgerStage[] =>
  (Object.keys(REQUIRES) as PipelineStageId[]).map(id => stage(id, over[id]))
/** Content and everything built from it is out of date; embeddings were never prepared. */
export const ledger: Ledger = {
  contract: 'readiness.v1', project_id: PROJECT, snapshot: snapshotSummary, ready: false, next_stage: 'catalog', jobs_enabled: false, active_group: null,
  stages: stages({
    structure: { outcome: 'partial', gaps: { failed: 2 } },
    embeddings: { state: 'missing', run_id: null, outcome: null, completed_at: null, reasons: ['EMBEDDING_MODEL_UNAVAILABLE'] },
    catalog: { state: 'stale', reasons: ['PROCESSING_AUTHORITY_CHANGED'] },
    architecture: { state: 'stale', reasons: ['CATALOG_AUTHORITY_CHANGED'], waiting_on: ['catalog'] },
    flow: { state: 'stale', reasons: ['ARCHITECTURE_AUTHORITY_CHANGED'], waiting_on: ['architecture'] },
  }),
}
export const readyLedger: Ledger = { ...ledger, ready: true, next_stage: null, stages: stages() }

export const pipelinePlan: PipelinePlan = {
  contract: 'pipeline.v1', project_id: PROJECT, snapshot_id: snapshot.id, snapshot: 'keep', include_embeddings: false, digest: 'd'.repeat(64), executable: true, runs: 3,
  stages: ledger.stages.filter(item => !item.optional).map(item => ({ stage: item.stage, action: item.state === 'fresh' ? 'skip' : 'run', state: item.state, reasons: item.reasons, run_id: item.run_id })),
  repository: { unchanged: true, reasons: [], added: 0, changed: 0, removed: 0, uncompared: 1, git_changed: false },
}
export const job = (over: Partial<Job> = {}): Job => ({
  project_id: PROJECT, id: '77777777-7777-4777-8777-777777777777', group: 'group-1', kind: 'catalog.build', job_class: 'cpu', state: 'running', waiting_reason: null,
  fingerprint: 'f'.repeat(64), attempt: 1, max_attempts: 3, cancel_requested: false, result: null, error_code: null, created_at: at, started_at: at, finished_at: null, ...over,
})

const entityBase: Entity = {
  entity_key: ENTITY, kind: 'symbol', language: 'Python', locator: 'app/orders/service.py', name: 'create_order', qualified_name: 'OrderService.create_order', symbol_kind: 'method',
  start_line: 41, end_line: 44, subject_entity_key: null, stored_coverage: 'complete', coverage_reason: null, context_coverage: 'full', context_reason: null,
  package_digest: 'a'.repeat(64), package_bytes: 420, limitations: [],
}
export const entities: EntityPage = {
  run_id: 'run-catalog', freshness_reasons: [], total: 3, limit: 200, offset: 0, items: [
    { ...entityBase, entity_key: 'file:service', kind: 'file', name: 'app/orders/service.py', qualified_name: null, symbol_kind: null, start_line: null, end_line: null },
    entityBase,
    { ...entityBase, entity_key: 'endpoint:orders', kind: 'api_endpoint', name: 'POST /api/orders', qualified_name: null, symbol_kind: null, locator: 'app/orders/routes_with_a_rather_long_module_name.py' },
  ],
}
const source = 'def create_order(self, payload):\n    order = Order(**payload)\n    self.session.add(order)\n    return order\n'
export const entity: EntityDetail = {
  run_id: 'run-catalog', freshness_reasons: [], entity: entityBase, gaps: {}, package_chunks: ['part-1'], omitted: [],
  evidence: [{ chunk_id: 'chunk-1', stable_key: 'part-1', content_hash: 'h'.repeat(64), start_offset: 900, end_offset: 900 + source.length, start_line: 41, end_line: 44, symbol_identity_id: 'orders-create', content: source, verified: true }],
  facts: [
    { fact_digest: '1'.repeat(64), fact_kind: 'signature', subject_entity_key: ENTITY, basis: 'parsed', rendered_text: 'method OrderService.create_order at app/orders/service.py lines 41–44', renderer_version: 'fact-renderer.v1', source_refs: [{ table: 'symbols', id: 'row-1', contract: null, locator: 'app/orders/service.py' }], derived: {}, verification: 'verified' },
    { fact_digest: '2'.repeat(64), fact_kind: 'recognizer_match', subject_entity_key: ENTITY, basis: 'pattern_only', rendered_text: 'unit-of-work.v1 (pattern only): create_order', renderer_version: 'fact-renderer.v1', source_refs: [], derived: { met: ['session_add'], unmet: ['session_import'] }, verification: 'verified' },
  ],
  neighbor_facts: [], outgoing: [], incoming: [], integrity_errors: [], related: {},
}

const catalogRun = {
  run_id: 'run-catalog', snapshot_id: snapshot.id, revision: 4, started_at: at, completed_at: at, outcome: 'complete' as const, structural_analysis_id: 'run-structure', processing_run_id: 'run-processing',
  catalog_digest: 'c'.repeat(64), portable_digest: 'c'.repeat(64), diagnostics: [], superseded: false, quarantined: false,
  coverage: { structure: { recorded: true, syntax_only_artifacts: 12, syntax_only_by_language: { Go: 9, Shell: 3 }, unsupported_source_artifacts: 2, unsupported_by_language: { Kotlin: 2 } } },
}
/** Go and Shell list declarations only, and Kotlin was not analysed at all. */
export const catalogStatus: CatalogStatus = { latest_attempt: catalogRun, active_run: catalogRun, freshness: 'fresh', freshness_reasons: [] }
export const interpretation: Entry = {
  entity_key: ENTITY, state: 'current', stale_reasons: [], mode: 'generated', reused_from_profile: null,
  interpretation: {
    interpretation_id: 'interpretation-1', provider: 'local', requested_model: 'stub', returned_model: 'stub-1', generator_profile_digest: 'p'.repeat(64),
    status: 'accepted_with_conflicts', created_at: at, context_coverage: 'full', unknowns: ['Who commits the session is not shown.'], integrity_errors: [],
    claims: [
      { ordinal: 0, category: 'behavior', text: 'Adds the new order to the session and returns it.', status: 'cited', basis_label: 'cited', assertion: null, assertion_outcome: 'matches_fact', scope_warning: false,
        citations: [{ evidence_id: 'C1', kind: 'chunk', basis: 'code', locator: 'app/orders/service.py', start_line: 43, end_line: 44, verification: 'verified', quote: '    self.session.add(order)\n    return order' }] },
      { ordinal: 1, category: 'behavior', text: 'The method is asynchronous.', status: 'conflicts_with_fact', basis_label: 'from_declarations_only', assertion: { kind: 'is_async' }, assertion_outcome: 'conflicts', scope_warning: false,
        citations: [{ evidence_id: 'F1', kind: 'fact', basis: 'facts', locator: 'app/orders/service.py', start_line: 41, end_line: 41, verification: 'verified', quote: 'def create_order(self, payload):' }] },
    ],
  },
}

export const generationStatus: GenerationStatus = { enabled: true, dependency_installed: true, key_present: true, configured: true, provider: 'gemini', model_id: 'stub-model', policy_version: 'v1', prompt_version: 'v1', guidance: '' }
/** The embedding and ranking models are not installed, so only exact and word search work. */
export const embeddings: EmbeddingStatus = {
  model: { available: false, path: '/cache', reason: 'MODEL_MANIFEST_MISSING' }, prepared: false, search_available: false, active_processing_run_id: 'run-processing', freshness_reasons: [], latest_attempt: null, active_run: null,
  contract: { digest: 'e'.repeat(64), provider: 'local', provider_version: '1', model_id: 'stub/embedding', model_revision: '1', dimensions: 384, backend: 'cpu', device: 'cpu', precision: 'float32', document_format: '', query_format: '', token_limit: 512, window_policy: '', pooling: '', normalization: '' },
}
export const reranker: RerankerStatus = {
  available: false, path: '/cache', reason: 'MODEL_MANIFEST_MISSING', runtime_verified: false, acquisition_command: 'buildlens reranking download-model',
  contract: { provider: 'local', provider_version: '1', model_id: 'stub/reranker', model_revision: '1', tokenizer_id: '', tokenizer_revision: '', backend: 'cpu', device: 'cpu', precision: 'float32', input_format: '', sequence_limit: 512, query_token_limit: 128, window_policy: '', aggregation: '', max_windows_per_candidate: 1, batch_size: 8, transformers_version: '1', torch_version: '1' },
}
const span = (start: number, end: number) => ({ start_line: start, end_line: end, start_column: 0, end_column: 0 })
const part = { artifact_processing_id: 'ap', artifact_id: 'a', locator: 'app/orders/service.py', chunk_id: 'chunk-1', stable_key: '5'.repeat(64), content_hash: 'h'.repeat(64), kind: 'function', ordinal: 0, span: span(41, 44), symbol_id: null, symbol_identity_id: null, heading_path: [], json_path: null, content: source }
const other = { ...part, chunk_id: 'chunk-2', stable_key: '6'.repeat(64), locator: 'app/orders/models.py', span: span(12, 13), content: 'class Order(Base):\n    __tablename__ = "orders"\n' }
const hit = (value: typeof part, rank: number): RetrievalHit => ({ ...value, rank, score_kind: 'lexical', score: 9 - rank, exact_rank: null, exact_matches: [], lexical: { rank, score: 9 - rank, field_scores: { content: 9 - rank } }, semantic: null, hybrid: null })
export const searchResponse: RetrievalResponse = {
  requested_mode: 'lexical', executed_mode: 'lexical', policy: { version: 'stage8.retrieval.v2', candidate_depth: 100, rrf_constant: 60, exact_precedence: true }, project_id: PROJECT, snapshot_id: snapshot.id,
  processing_run_id: 'run-processing', processing_revision: 1, processing_coverage: {}, embedding_run: null, embedding_contract: null,
  components: { exact: { state: 'completed', candidate_count: 0, candidate_count_is_bounded: true, truncated: false }, lexical: { state: 'completed', candidate_count: 2, candidate_count_is_bounded: true, truncated: false }, semantic: { state: 'not_requested', candidate_count: 0, candidate_count_is_bounded: true, truncated: false } },
  candidate_depth: 100, candidates_truncated: false, returned_count: 2, hits: [hit(part, 1), hit(other, 2)],
}
const packed = (value: typeof part, rank: number): ContextEvidence => ({ ...value, unit_anchor: value.locator, part_index: 0, retrieval: hit(value, rank), retrieved_directly: true, selected_as_seed: true, expanded_from: [], rerank_score: null, rerank_rank: null, rerank_window_count: null, rerank_winning_window: null, context_cost: 260 })
export const contextResponse: ContextResponse = {
  project_id: PROJECT, snapshot_id: snapshot.id, query: 'create order', ranking_policy: 'local_cross_encoder', processing_run_id: 'run-processing', processing_revision: 1, processing_contract: {}, embedding_run_id: null,
  policy: { version: 'stage9.context.v2', candidate_depth: 100, rerank_depth: 30, seed_count: 5, neighbours_per_seed: 2, expanded_observation_limit: 20, item_limit: 12, byte_limit: 8000, max_windows_per_candidate: 1, max_scoring_windows: 60, inference_batch_size: 8, request_deadline_seconds: 20, rerank_deadline_seconds: 10, hydrated_source_byte_limit: 100000, response_byte_limit: 100000 },
  retrieval: { requested_mode: 'lexical', executed_mode: 'lexical', candidate_count: 7, candidate_depth: 100, candidates_truncated: false, exact_count: 0, lexical_count: 7, semantic_count: 0 },
  reranker_state: 'skipped_query_limit', reranker_contract: null, item_count: 2, items: [packed(part, 1), packed(other, 2)],
  decisions: [{ chunk_id: 'chunk-3', stable_key: '7', locator: 'app/orders/legacy.py', stage: 'packing', disposition: 'excluded', reason: 'remaining_budget', related_chunk_ids: [], retrieval_rank: 3, rerank_rank: null, rerank_score: null }],
  budget: { measurement: { unit: 'utf8_bytes', policy: 'canonical-json-evidence.v2', exact: true, tokenizer_id: null, tokenizer_revision: null }, limit: 8000, used: 520, framing_cost: 20, remaining: 7480, per_item_costs: {}, generation_token_count: null },
}
const asked = (id: string, item: ContextEvidence) => ({ evidence_id: id, project_id: PROJECT, snapshot_id: snapshot.id, processing_run_id: 'run-processing', processing_revision: 1, embedding_run_id: null, coordinate_convention: '', item })
/** The answer cites the second part first, so page numbers differ from the server's own IDs. */
export const askResponse: AskResponse = {
  request_id: 'request-1', status: 'answered', reason: null,
  answer: { text: '', statements: [{ text: 'Orders are stored in the orders table.', support: 'direct', evidence_ids: ['E2'] }, { text: 'The caller is probably responsible for the commit.', support: 'inference', evidence_ids: ['E1', 'E2'] }] },
  citations: [], evidence: [asked('E1', contextResponse.items[0]), asked('E2', contextResponse.items[1])], context: contextResponse, generation_decisions: [], generation_policy: { version: 'v1' }, model_contract: { provider: 'gemini', model_id: 'stub-model' },
  returned_model: 'stub-model', generation_state: 'completed', original_context_digest: '', evidence_digest: '', prompt_version: 'v1', output_version: 'v1', packing_version: 'v1', fixed_tokens: null, question_tokens: null,
  prompt_measurement: null, usage_input_tokens: 812, usage_output_tokens: null, context_seconds: .1, counting_seconds: .1, generation_seconds: 1.2, total_seconds: 1.4,
}

const flowRun = { run_id: 'run-flow', revision: 3, outcome: 'complete' as const, graph_digest: 'g'.repeat(64), coverage: {}, failure_code: null, superseded: false, contract: {} }
export const flowStatus: FlowStatus = { latest_attempt: flowRun, active_run: flowRun, freshness: 'fresh', freshness_reasons: [], inputs_ready: true }
export const flowEntries: EntryPage = {
  run_id: 'run-flow', freshness_reasons: [], mode: null, total: 2, items: [
    { key: ENTRY, kind: 'http_endpoint', label: 'POST /api/orders', locator: 'app/orders/routes.py', target: 'scope:create', tier: 'derived', conditions: [] },
    { key: 'entry:http:GET:/api/orders', kind: 'http_endpoint', label: 'GET /api/orders', locator: 'app/orders/routes.py', target: 'scope:list', tier: 'derived', conditions: [] },
  ],
}
const step = (id: string, from: string, to: string | null, relation: string, over: Partial<TraceStep> = {}): TraceStep => ({
  id, from, to, relation, edge: `${from}>${to}`, family: 'invocation', resolution: { tier: 'derived', rule: 'py-call-resolution.v1', conditions: [] },
  reachability: { verdict: 'reachable_in_model' }, path_condition: { terms: [], approximate: false },
  feasibility: { verdict: 'consistent_in_fragment', fragment: 'flow-feasibility.v1', assumptions: [] }, attributes: {}, lane: 'main', evidence: ['e'.repeat(64)], ...over,
})
const hop = (id: string, label: string, depth: number, layer: string, over: Partial<TraceHop> = {}): TraceHop => ({ id, node: `n:${id}`, kind: 'scope', label, locator: 'app/orders/service.py', context: null, depth, lane: 'main', layer, identity: null, ...over })
export const trace: FlowTrace = {
  contract: 'flow-trace.v2', direction: 'forward', status: 'incomplete_evidence',
  hops: [
    hop('H0', 'POST /api/orders', 0, 'Entry', { locator: 'app/orders/routes.py' }), hop('H1', 'create_order', 1, 'Route', { locator: 'app/orders/routes.py' }),
    hop('H2', 'OrderService.create_order', 2, 'Service', { identity: 'orders-create' }), hop('H3', 'Session.add', 3, 'Database', { kind: 'db_operation' }),
    hop('H4', '201 (return)', 2, 'Route', { kind: 'response_outcome', locator: 'app/orders/routes.py' }), hop('H5', 'send_confirmation', 2, 'Service', { lane: 'fastapi_background' }),
    hop('H6', '409 (raise)', 2, 'Route', { kind: 'response_outcome', locator: 'app/orders/routes.py' }),
  ],
  steps: [
    step('S0', 'H0', 'H1', 'handled_by'),
    step('S1', 'H1', 'H2', 'invokes', { line: 22, resolution: { tier: 'inferred', rule: 'receiver-type.v1', conditions: ['RECEIVER_FROM_ANNOTATION'] } }),
    step('S2', 'H2', 'H3', 'performs', { line: 43 }),
    step('S3', 'H2', null, 'unresolved', { line: 44, resolution: { tier: 'unknown', rule: 'py-call-resolution.v1', conditions: [] } }),
    step('S4', 'H1', 'H6', 'raises_to', { line: 25, path_condition: { terms: [[{ op: 'truthy', value: true, var: { scope: 'm.1', name: 'duplicate', definitions: [1] } }]], approximate: false } }),
    step('S5', 'H1', 'H4', 'exits_with', { line: 28 }),
    step('S6', 'H4', 'H5', 'response_boundary', { lane: 'fastapi_background', feasibility: { verdict: 'undetermined', fragment: 'flow-feasibility.v1', assumptions: [] } }),
  ],
  segments: [], lanes: [{ id: 'main', order: 'SEQUENTIAL_BY_CFG_WITHIN_A_SCOPE' }, { id: 'fastapi_background', order: 'ORDER_NOT_DETERMINED' }],
  gaps: [{ kind: 'unresolved_callsite', step: 'S3', reasons: ['RECEIVER_TYPE_UNKNOWN'] }], boundaries: [], caveats: [], path_tier: 'unknown',
  effects: [{ step: 'S2', operation: 'dbop:add', class: 'insert', tables: ['db_table:orders'], state: 'commit_reached', commit_position: { code: 'COMMIT_AFTER_RESPONSE_SENT', via: 'dependency_teardown' }, conditions: [], claim: 'a commit is reached on the path, and it may still raise' }],
  absence: [], levels: {},
  run_id: 'run-flow', graph_digest: 'g'.repeat(64), query: {}, verification: 'verified', trace_digest: 't'.repeat(64), freshness_reasons: [],
}
const archRun = { run_id: 'run-arch', snapshot_id: snapshot.id, revision: 4, started_at: at, completed_at: at, outcome: 'partial' as const, catalog_run_id: 'run-catalog', graph_digest: 'g'.repeat(64), architecture_digest: 'a'.repeat(64), portable_digest: null, diagnostics: [], superseded: false, quarantined: false,
  coverage: { structure: { recorded: true, syntax_only_artifacts: 3, syntax_only_by_language: { Go: 2, SQL: 1 }, unsupported_source_artifacts: 1, unsupported_by_language: { Kotlin: 1 } } } }
export const architectureStatus: ArchitectureStatus = { latest_attempt: archRun, active_run: archRun, freshness: 'fresh', freshness_reasons: [], catalog_ready: true }
const scoped = { run_id: 'run-arch', freshness_reasons: [], verification: 'verified' }
export const archNode = (key: string, over: Partial<ArchNode> = {}): ArchNode => ({
  key, kind: key.split(':')[0], parent_key: null, name: key.replace(/^\w+:/, '').split('/').pop()!, locator: null, language: null, catalog_entity_key: null, coverage_state: 'analysed', attributes: {}, metrics: {}, evidence: [], ...over,
})
export const archEdge = (from: string, to: string | null, over: Partial<ArchEdge> = {}): ArchEdge => ({
  key: `imports|${from}|${to ?? 'unresolved'}`, kind: 'imports', source_key: `module:${from}`, target_key: to ? `module:${to}` : null, target_text: null, tier: 'derived', resolution_status: 'resolved', import_class: 'unconditional', count: 1, attributes: {}, conditions: [], evidence: [{ source: 'architecture', digest: 'e'.repeat(64) }], ...over,
})
const [SERVICE, MODELS, ROUTES] = ['app/orders/service.py', 'app/orders/models.py', 'app/orders/routes.py']
export const archEdges = {
  models: archEdge(SERVICE, MODELS, { count: 2 }), back: archEdge(MODELS, SERVICE, { import_class: 'deferred', tier: 'inferred', conditions: ['SEVERAL_PYTHON_ROOTS'] }), routes: archEdge(ROUTES, SERVICE),
  unknown: archEdge(SERVICE, null, { target_text: 'shared.money', tier: 'unknown', resolution_status: 'not_found', conditions: ['IMPORT_NOT_FOUND'] }),
}
const serviceNode = archNode(`module:${SERVICE}`, { locator: SERVICE, language: 'Python', catalog_entity_key: ENTITY, metrics: { fan_in: 1, fan_out: 2, external_packages: 1, unresolved_names: 1 }, attributes: { literals: 'extracted' } })
const folders = [archNode('container:app/orders', { attributes: { python_package: true } }), archNode('container:app/billing'), archNode('container:web', { coverage_state: 'derived' })]
export const archOverview: Overview = { ...scoped, workspaces: [archNode('workspace:.', { attributes: { manifests: ['pyproject.toml'] } })], node_counts: { module: 41, container: 9, external_package: 12, api_endpoint: 6, db_table: 4 }, edge_counts: {}, component_counts: { 'module:S4': 1 }, diagnostic_counts: { IMPORT_NOT_FOUND: 2, IMPORT_CYCLE: 1 },
  coverage: { alias: { statements: 3, prefixes: { '@/': 3 } }, statements: { by_resolution: { resolved: 118, external: 64, unresolved: 5 }, by_class: { unconditional: 170, deferred: 17 }, unresolved_reasons: { IMPORT_NOT_FOUND: 3, ALIAS_NOT_RESOLVED: 2 } } } }
export const archTree: Tree = { ...scoped, parent: null, children: folders, diagnostic_counts: { 'container:app/orders': 2 } }
export const archDetail: NodeDetail = { ...scoped, node: serviceNode, chain: [folders[0]], children: [], outgoing: [archEdges.models, archEdges.unknown], incoming: [archEdges.routes], outgoing_total: 2, incoming_total: 1, components: [], diagnostics: [] }
const gaps = { complete: false, unknown_exits: [archEdges.unknown], coverage_gaps: ['module:app/orders/legacy.go'], run_gaps: ['OPAQUE_DYNAMIC_IMPORTS_PRESENT'] }
export const archDependencies: Dependencies = { ...scoped, origin: serviceNode.key, origins: [serviceNode.key], direction: 'out', class_set: 'S2', max_depth: 32, search: 'complete', frontier: 0, reached: [{ node: `module:${MODELS}`, depth: 1, path: [archEdges.models.key] }], nodes: {}, edges: { [archEdges.models.key]: archEdges.models }, gaps, by_container: {} }
export const archMatrix: Matrix = { ...scoped, parent: archNode('workspace:.'), class_set: 'S2', children: folders, cells: [{ source: folders[0].key, target: folders[1].key, count: 7, edges: 3, classes: {} }, { source: folders[1].key, target: folders[0].key, count: 2, edges: 1, classes: {} }], cyclic_pairs: [[folders[0].key, folders[1].key]] }
export const archNear: Neighbourhood = { ...scoped, origin: serviceNode.key, class_set: 'S2', radius: 1, nodes: [serviceNode, archNode(`module:${MODELS}`), archNode(`module:${ROUTES}`)], edges: [archEdges.models, archEdges.routes], truncated: false, total_nodes: 3 }
export const archCycles: Cycles = { ...scoped, items: [{ key: 'c1', level: 'module', class_set: 'S4', scope_key: null, members: [`module:${SERVICE}`, `module:${MODELS}`], witness: [archEdges.models.key, archEdges.back.key], attributes: {}, evidence: [] }], edges: { [archEdges.models.key]: archEdges.models, [archEdges.back.key]: archEdges.back }, total: 1 }
export const archFindings: DiagnosticPage = { ...scoped, items: [{ ordinal: 1, code: 'IMPORT_NOT_FOUND', category: 'resolution', tier: 'observed', subjects: [`module:${SERVICE}`], attributes: { targets: ['shared.money'], names: 1 }, evidence: [] }], total: 1, limit: 200, offset: 0, counts: { IMPORT_NOT_FOUND: 1 } }
const apiBranch = (over: Partial<ApiBranch>): ApiBranch => ({ display: '/api/orders', destination: 'same_origin', outcome: 'conditional_candidate', candidates: [], conditions: [], reasons: [], host: null, port: null, scheme: null, ...over })
const endpointNode = archNode('endpoint:symbol:app/orders/routes.py#create_order', { kind: 'api_endpoint', attributes: { function: 'create_order', methods: ['POST'], paths: [{ path: '/api/orders', reasons: [], conditions: [] }], reasons: [] } })
export const archApi: ApiView = { ...scoped, endpoints: [endpointNode], endpoints_total: 1, clients: [archNode('client:web/api.ts:4', { kind: 'client_call', locator: 'web/api.ts', attributes: { line: 4, method: 'POST', branches: [
  apiBranch({ candidates: [endpointNode.key], conditions: ['BASE_FROM_FALLBACK_LITERAL'] }), apiBranch({ display: '{…}/orders', outcome: 'opaque_origin', reasons: ['BASE_UNKNOWN'] })] } })], clients_total: 1, destinations: [], routers: [], connections: [], outcome_counts: { conditional_candidate: 1, opaque_origin: 1 }, coverage: { endpoints: { total: 1, with_full_path: 1 } }, limit: 100, offset: 0 }
const archView = (name: ViewName, over: Partial<ViewResult>): ViewResult => ({ ...scoped, name, nodes: [], nodes_total: 0, edges: [], edges_total: 0, diagnostics: [], coverage: {}, limit: 500, ...over })
export const archViews: Record<ViewName, ViewResult> = {
  integrations: archView('integrations', { nodes: [archNode('external_package:pypi:fastapi', { name: 'fastapi', attributes: { origin: 'declared', ecosystem: 'pypi' }, metrics: { importing_modules: 8 } }), archNode('external_package:pypi:yaml', { name: 'yaml', attributes: { origin: 'not_matched_to_declaration', ecosystem: 'pypi' } })], nodes_total: 2 }),
  database: archView('database', { nodes: [archNode('db_table:orders', { attributes: { models: [{ model: 'Order' }], migrations: [] } })], nodes_total: 1, coverage: { database: { absence_gaps: ['FILE_NOT_ANALYSED'], not_covered: ['raw SQL'] } }, diagnostics: [{ ordinal: 7, code: 'ABSENCE_NOT_DETERMINABLE', category: 'database', tier: 'unknown', subjects: ['db_table:orders'], attributes: { claim: 'NO_OBSERVED_MIGRATION', blocking_gaps: ['FILE_NOT_ANALYSED'] }, evidence: [] }] }),
  frontend: archView('frontend', { nodes: [archNode('frontend_route:1', { attributes: { full_path: '/orders/:id', element: 'OrderPage' } })], nodes_total: 1, coverage: { frontend_routes: { not_covered: ['lazy() elements'] } } }),
  subsystems: archView('subsystems', { nodes: [archNode('layer_candidate:container:app', { name: 'app', attributes: { order: [['container:app/api'], ['container:app/orders', 'container:app/billing']], cyclic_groups: [], inversions: [] } }), archNode('functional_slice:orders', { name: 'orders', attributes: { exclusive: 3, shared: 1, grouping: [] } })], nodes_total: 2 }),
}
export const archRules: RuleResults = { ...scoped, rule_set_version: 2, rule_set_digest: 'd'.repeat(64), result_key: 'k'.repeat(64), results: [
  { rule: { name: 'models stay below services', kind: 'forbid', from: ['**/models.py'], to: ['**/service.py'] }, outcome: 'not_satisfied', witnesses: [archEdges.back], witness_total: 1, witness_min_tier: 'inferred', classes_evaluated: ['deferred'], coverage_qualifier: [], matched: {} },
  { rule: { name: 'billing is separate', kind: 'forbid', from: ['app/billing/**'], to: ['app/orders/**'] }, outcome: 'not_determinable', witnesses: [], witness_total: 0, witness_min_tier: null, classes_evaluated: [], coverage_qualifier: ['UNRESOLVED_IMPORTS', 'FILE_SYNTAX_ONLY'], matched: {} },
] }
const impactSteps = [
  { key: 'e1', source: 'symbol:orders-create', target: 'symbol:orders-route', relation: 'called_by', tier: 'derived' as const, reached_label: 'create_order', locator: 'app/orders/routes.py', conditions: [] },
  { key: 'e2', source: 'symbol:orders-route', target: 'entry:orders', relation: 'handles', tier: 'inferred' as const, reached_label: 'POST /api/orders', locator: 'app/orders/routes.py', conditions: ['ROUTER_PREFIX_UNKNOWN'] },
]
export const impactReport: ImpactReport = {
  contract: 'impact.v6', mode: 'hypothesis', authority: { old: { snapshot_id: snapshot.id }, new: null }, status: 'evidence_incomplete', result_digest: '7'.repeat(64),
  gaps: ['LANGUAGE_NOT_COVERED', 'HYPOTHESIS_CANDIDATE_LOCAL_RELATIONSHIPS_ONLY'],
  changes: [
    { id: 'c1', entity: 'OrderService.create_order', locator: 'app/orders/service.py', property: 'signature', before: { parameters: ['self', 'order'] }, after: { parameters: ['self', 'order', 'notify'] }, old_line: 41, new_line: 41 },
    { id: 'c2', entity: 'OrderService.create_order', field: 'accepted', locator: 'app/orders/service.py', property: 'return_field', before: true, after: null, old_line: 47 },
  ],
  findings: [
    { origin: 'c1', entity: 'create_order', locator: 'app/orders/routes.py', side: 'new', property: 'signature', mechanism: 'compatibility', consequence: 'missing_required_argument', distance: 'direct', relationship_tier: 'derived', witness: { line: 21, caller: 'create_order', target: 'create_order' }, priority: { level: 'review_first', reasons: ['INVOCATION_CONTRACT', 'ASSERTION_NOT_DISCOVERED'] } },
    { origin: 'c2', entity: 'OrderPage.submit', locator: 'web/src/OrderPage.tsx', side: 'old', property: 'return_field', mechanism: 'data', consequence: 'matched_cross_file_field_consumer', distance: 'indirect', relationship_tier: 'inferred', witnesses: [{ conditions: ['MODELED_NORMAL_RETURN_ONLY'], steps: impactSteps, local: { line: 64, locator: 'web/src/OrderPage.tsx' } }], uncertainty: ['HTTP_CLIENT_FIELD_BEHAVIOR_UNVERIFIED'], priority: { level: 'review', reasons: ['MATCHED_VALUE_CONSUMER'] } },
    { origin: 'c1', entity: 'entry:orders', label: 'POST /api/orders', side: 'old', property: 'signature', mechanism: 'structural', consequence: 'potential_exposure', distance: 'indirect', relationship_tier: 'inferred', witnesses: [{ conditions: [], steps: impactSteps }], priority: { level: 'inspect', reasons: ['STRUCTURAL_EXPOSURE'] } },
  ],
  tests: [{ origin: 'c2', test: 'test_create_order_is_accepted', locator: 'tests/orders/test_service.py', property_assertions: [{ line: 18 }], condition_specific_execution: 'unmeasured' }],
  verification_gaps: [{ origin: 'c1', property: 'signature', locator: 'app/orders/service.py', reason: 'NO_APPLICABLE_ASSERTION_DISCOVERED_IN_ANALYZED_SCOPE' }],
  frontier: [{ subject: 'symbol:payments-charge', side: 'old', property: 'signature', mechanism: 'structural', origin: 'c1' }],
}
export const impactHistory: { items: SavedImpact[] } = { items: [{ result_digest: impactReport.result_digest, created_at: at, mode: 'hypothesis', status: 'evidence_incomplete' }] }
export const impactCheck: ImpactVerification & { result_digest: string } = { result_digest: impactReport.result_digest, status: 'qualified', reasons: ['IMPACT_CONTRACT_CHANGED'], integrity: 'verified', freshness: 'stale', compatibility: 'changed', evidence_verification: 'complete', analysis_completeness: 'evidence_incomplete' }

export const REVISION = '77777777-7777-4777-8777-777777777777'
export const planSummary: PlanSummary = { id: PLAN, objective: 'Reject duplicate orders without breaking existing clients', snapshot_id: snapshot.id, status: 'published', parent: REVISION }
const planContent: PlanContent = {
  intent: { snapshot_id: snapshot.id, objective: planSummary.objective, requirements: [{ id: 'r1', text: 'Existing clients keep working', hard: true, family: 'api' }], constraints: [], locators: ['app/orders/service.py'], symbols: [] },
  evidence: [
    { id: 'ev-1', kind: 'chunk', key: 'chunk-1', digest: '9'.repeat(64), locator: 'app/orders/service.py', line: 41, replay: 'native', tool: 'search_repository', receipt: 'receipt-1', authority: { processing: 'run-processing' }, observation: null },
    { id: 'ev-2', kind: 'architecture_edge', key: 'edge-1', digest: null, locator: 'app/orders/routes.py', line: 3, replay: 'native', tool: 'query_architecture', receipt: 'receipt-1', authority: { architecture: 'run-arch' }, observation: 'app/orders/routes.py imports app/orders/service.py' },
  ],
  draft: {
    recommended: 'idempotency-key', assumptions: ['Clients can send a header'], decisions: [{ id: 'd1', question: 'How long is a key remembered?', consequence: 'A short time lets old duplicates through.', evidence: [] }],
    strategies: [{
      id: 'idempotency-key', title: 'Remember a key for each request', rationale: 'The client sends a key, and a second request with the same key returns the first order.', tradeoffs: ['Every client has to send the key'],
      changes: [{ id: 'c1', description: 'Look up the key before the order is stored', target: 'app/orders/service.py', evidence: ['ev-1', 'ev-2'] }],
      risks: [{ title: 'Two requests at the same moment', consequence: 'Both can pass the lookup.', severity: 'critical', uncertainty: 'the isolation level is not known', evidence: ['ev-1'] }], decisions: [],
      tasks: [
        { id: 't2', title: 'Use the key in the service', phase: 'implementation', changes: ['c1'], requirements: ['r1'], prerequisites: [{ task: 't1', kind: 'implementation', reason: 'the column must exist' }], requires: [], effects: [], verification: [{ obligation: 'ob-1', target: 'POST /api/orders', property: 'duplicate_result', scope: 'all', input: 'two identical requests', expected: 'one row' }] },
        { id: 't1', title: 'Add a unique column', phase: 'implementation', changes: [], requirements: [], prerequisites: [], requires: [], effects: [] },
      ],
    }],
  },
  assertions: [
    { id: 'a1', text: 'create_order stores the order without looking for a duplicate', classification: 'inferred', origin: 'model', evidence: ['ev-1'] },
    { id: 'a2', text: 'Recorded chunk in the selected producer scope.', classification: 'known', origin: 'producer', evidence: ['ev-1'] },
  ],
  order: { 'idempotency-key': ['t1', 't2'] },
  checks: [{ code: 'PROPOSED_CHANGE_IMPACT_UNRESOLVED', status: 'undetermined', strategy: 'idempotency-key', subjects: ['c1'], evidence: [] }, { code: 'REQUIREMENT_VERIFICATION_COVERAGE', status: 'supported_satisfaction', strategy: 'idempotency-key', subjects: ['r1'], evidence: [] }],
  obligations: [{ id: 'ob-1', origin: 'derived', family: 'api', target: 'POST /api/orders', property: 'duplicate_result', setup: 'Send the same request twice.', assertion: 'One order exists.', critical: true, status: 'unresolved', reason: 'VERIFICATION_TASK_REQUIRED', strategy: 'idempotency-key', change: 'c1', requirement: 'r1', evidence: ['ev-1'], test_signals: [] }],
  gaps: ['RETRIEVAL_LEXICAL_FALLBACK'], analysis: [], receipts: ['receipt-1'],
  provider_activity: [{ attempt: 'attempt-1', provider: 'gemini', model: 'stub-model', status: 'completed' }],
  assessments: [{ strategy: 'idempotency-key', status: 'conditional', violations: [], unknowns: ['PROPOSED_CHANGE_IMPACT_UNRESOLVED'] }],
}
export const plan: PlanState = {
  ...planContent, id: PLAN, status: 'draft', active: false, parent: null, provider_enabled: true, provider_activity: planContent.provider_activity!,
  candidates: [{ id: 'cand-1', strategy: 'idempotency-key', locator: 'app/orders/service.py', operations: [{ kind: 'require_parameter', target: 'create_order', member: 'key', value: null }], baseline: { flow: 'run-flow' }, digest: 'e'.repeat(64), status: 'pending', result: null, reason: null }],
}
export const retained: Retained = {
  revision: { ...planContent, id: REVISION, completeness: 'qualified', analytical_validity: 'qualified', contract: 'plan.v2' }, digest: 'f'.repeat(64),
  approval: 'strategy_scoped', freshness: 'current', integrity: 'retained_payload_valid', evidence_verification: 'native_revalidation_required', changed_authority: [],
}
export const planRevisions: RevisionSummary[] = [{ id: REVISION, digest: 'f'.repeat(64), snapshot_id: snapshot.id, created_at: at }]
export const receipt: Receipt = { invocation_id: 'receipt-1', name: 'search_repository', outcome: 'succeeded', code: null, elapsed_ms: 41, gaps: ['RETRIEVAL_LEXICAL_FALLBACK'], authority: {} }

const investigationId = '88888888-8888-4888-8888-888888888888'
export const investigation: Investigation = {
  id: investigationId, checkpoint: 9, status: 'completed', intent: { question: 'Why is the same order stored twice?', snapshot_id: snapshot.id, baseline_id: null, locators: [], identifiers: ['create_order'], profile: 'local', model_opt_in: false },
  effective_profile: { name: 'local', native_attempts: 12, model_attempts: 0, active_ms: 75_000, rows: 8192, graph_pages: 16 }, usage: { native_attempts: 7, active_ms: 3400 }, pending: null, limits: ['STATIC_INVESTIGATION_NO_RUNTIME_VERIFICATION', 'RETRIEVAL_LEXICAL_FALLBACK'],
  questions: [
    { id: 'q1', text: 'Which admitted declarations and source windows match the objective?', disposition: 'resolved', evidence: ['found-1'], limits: [] },
    { id: 'q2', text: 'Which runtime observation could distinguish the surviving explanations?', disposition: 'unresolved', evidence: [], limits: ['NO_EXECUTION_CAPABILITY'] },
  ],
  hypotheses: [{
    id: 'h1', prediction: 'create_order stores a row without looking for an earlier one', refuter_or_gap: 'A unique constraint in the database would refuse the second row.',
    mechanical: [{ rule: 'source.v1', outcome: 'established', proposition: { subject: 'create_order', property: 'stores_without_lookup', condition: ['IF_CALL_EXECUTED'] }, witnesses: ['found-1'], limits: ['TYPED_SOURCE_WITNESS_NO_EXECUTION_VERDICT'] }],
    interpretation: { attributed_to: 'model', text: 'Two quick requests would both reach the insert.', premises: ['found-1'], counterevidence: ['found-2'], alternatives: ['The client may send the request twice.'], status: 'supported_conditional' },
  }],
  evidence: [
    { id: 'found-1', receipt: 'receipt-1', snapshot: snapshot.id, tool: 'read_file', handle: { kind: 'artifact', key: 'artifact-1', locator: 'app/orders/service.py', line: 43, replay: 'native', digest: null, observation: null }, captured: { locator: 'app/orders/service.py', start_line: 41, end_line: 44, text: 'def create_order(self, order):\n    row = Order(**order.dict())\n    self.session.add(row)\n    return row\n' }, limits: [] },
    { id: 'found-2', receipt: 'receipt-1', snapshot: snapshot.id, tool: 'query_architecture', handle: { kind: 'architecture_edge', key: 'edge-1', locator: 'app/orders/models.py', line: 12, replay: 'native', digest: null, observation: 'orders.reference is declared unique' }, captured: null, limits: ['DECISIVE_CAPTURE_UNAVAILABLE_REPLAY_REQUIRED'] },
  ],
  report: { integrity_digest: '6'.repeat(64), stop_reason: 'coverage_boundary', next_check: 'Send the same request twice and count the rows.', surviving_alternatives: ['The client may send the request twice.'] },
}
export const investigationReport: ReportInspection = { integrity: 'intact', freshness: 'historical_or_unavailable', evidence_verification: 'replay_required', evidence_availability: 'producer_handles_and_selective_captures', contract_compatibility: 'report_compatible_native_producers_require_replay' }

const depth: LabStatus['pipelines'][number]['params'][string] = { kind: 'int', default: 32, minimum: 1, maximum: 100, choices: [], help: 'Ranked retrieval depth' }
export const labStatus: LabStatus = {
  contract: 'stage12.lab.v1', python: '3.14.6', lab_database_configured: false, generation: { enabled: false, state: 'offline-only (no external provider calls)' },
  extras: { 'lab-langchain': { 'langchain-core': '1.7.0' }, 'lab-llamaindex': { 'llama-index-core': null } }, extras_installed: { 'lab-langchain': true, 'lab-llamaindex': false }, isolated_environments: { 'langchain-postgres': false },
  models: { embedding: { available: true, contract: 'bge-small' }, reranker: null },
  pipelines: [
    { id: 'native.context', family: 'native', label: 'Native BuildLens Stage 9 context', outcome: 'N0', corpus_modes: ['native_chunks'], native_chunk_identity: true, available: true, reasons: [], params: { mode: { kind: 'choice', default: 'hybrid', minimum: null, maximum: null, choices: ['lexical', 'hybrid'], help: '' } } },
    { id: 'langchain.vector', family: 'langchain', label: 'LangChain InMemoryVectorStore retriever', outcome: 'LC-B', corpus_modes: ['native_chunks', 'artifact_sources'], native_chunk_identity: true, available: true, reasons: [], params: { k: depth, synthesis: { kind: 'bool', default: true, minimum: null, maximum: null, choices: [], help: '' } } },
    { id: 'langchain.pg_custom', family: 'langchain', label: 'Custom LangChain VectorStore on pgvector (lab database)', outcome: 'LS-1', corpus_modes: ['native_chunks'], native_chunk_identity: true, available: false, reasons: ['BUILDLENS_LAB_DATABASE_URL is not configured'], params: { k: depth } },
  ],
}
const labCorpus = { mode: 'native_chunks', include_unsupported: false, filters: { locator_prefix: 'app/', language: null, kind: null } }
export const labExperiments: { experiments: StoredExperiment[] } = { experiments: [
  { name: 'native', pipeline: 'native.context', corpus: labCorpus, embedding: { source: 'reuse-stored' }, params: { mode: 'hybrid' }, contract: 'stage12.lab.v1', valid: true, digest: '1'.repeat(64) },
  { name: 'lc-vector', pipeline: 'langchain.vector', corpus: labCorpus, embedding: { source: 'reuse-stored' }, params: { k: 16, synthesis: false }, contract: 'stage12.lab.v1', valid: true, digest: '2'.repeat(64) },
  { name: 'old-one', valid: false, error: 'CONFIG_PIPELINE_UNKNOWN' },
] }
const labStep = (seq: number, kind: string, name: string, framework_event: string, duration_ms: number, parent: number | null = null): LabStep => ({ seq, kind, name, framework_event, duration_ms, attributes: {}, item_refs: [], parent })
const nativeSteps = [labStep(1, 'retrieve', 'Stage 8 hybrid', 'buildlens.retrieval', 0), labStep(2, 'other', 'ContextService.build total', 'buildlens.context', 41.2)]
const labItem = (ref: string, rank: number, locator: string, found = true): LabItem => ({ ref, rank, text_sha256: `text-${ref}`, text_bytes: 31, locator, artifact_fingerprint: 'print', span: found ? { start_offset: 0, end_offset: 31 } : null, anchored: found, chunk_id: found ? ref : null, score: 0.5, score_kind: 'cosine', detail: {} })
export const labResult = (pipeline: string, ranked: LabItem[], extra: Partial<LabResult> = {}): LabResult => ({
  pipeline, config_digest: pipeline, question: 'q', retrieved: ranked, ranked, context: ranked.slice(0, 1), packing: {}, steps: [labStep(1, 'retrieve', 'retriever', 'on_retriever_end', 2.4)], answer: null, info: {},
  timings: { total_ms: 52, worker_ms: 31, bridge_ms: 4 }, texts: Object.fromEntries(ranked.map(item => [item.text_sha256, 'def create_order(self, order): ...'])), verification: { rebound_chunks: 2, verified_slices: 0, composite: 0, rejected_anchors: 0 }, ...extra })
export const labProbe = { question: 'q', overlap: { '0-1': { '1': 1 } }, results: [
  { ok: true, result: labResult('native.context', [labItem('c1', 1, 'app/orders/service.py'), labItem('c2', 2, 'app/orders/models.py')], { timings: { pipeline_ms: 41.2, total_ms: 43 }, verification: { native: true }, steps: nativeSteps }) },
  { ok: true, result: labResult('langchain.vector', [labItem('c2', 1, 'app/orders/models.py'), labItem('x9', 2, 'app/orders/routes.py', false)], { verification: { rebound_chunks: 1, rejected_anchors: 1 } }) },
] }
const labIndex = 'c'.repeat(64)
export const labManifest: IndexManifest = {
  index_id: labIndex, pipeline: 'langchain.ingest', config: { name: 'lc-ingest', pipeline: 'langchain.ingest' }, built_at: at, nodes: 2, embedding: { source: 'compute', reused: 0, computed_via_bridge: 2 }, reuse_verification: { applicable: false },
  gateway: { mode: 'artifact_sources', documents: 139, skipped: { PROCESSING_UNSUPPORTED: 28, SOURCE_DIFFERS_FROM_SNAPSHOT: 16 }, available_locators: ['app/orders/service.py'] }, build_ms: 16_904.6, worker_peak_rss: 242_941_952, framework_versions: { 'langchain-core': '1.7.0' }, corpus_digest: '3'.repeat(64),
}
export const labIndexes = { indexes: [{ index_id: labIndex, config: labManifest.config, built_at: at, nodes: 2, embedding: null, reuse_verification: null, corpus_digest: '3'.repeat(64) }] }
export const labCuts: Boundaries = { index_id: labIndex, pipeline: 'langchain.ingest', locator: 'app/orders/service.py', text: 'import json\n\ndef create():\n    return 1\n', native_spans: [[0, 12, 'native', 'c1'], [13, 40, 'native', 'c2']], framework_spans: [[0, 27, 'indexed', 'n1'], [27, 40, 'indexed', 'n2'], [null, null, 'unanchored', 'n3']] }
export const labRuns = { runs: [{ run_id: 'bench-1', files: ['manifest.json', 'scores.json', 'summary.md'] }, { run_id: 'ld1', files: ['loader-diff.json'] }] }
export const labScores: Scores = {
  run_id: 'bench-1', status: 'completed', counts: { success: 9, error: 0 }, dataset: { id: 'buildlens-native', version: '4', review_status: 'approved' },
  tiers: { approved: 'Only pipelines returning BuildLens chunks.', span: 'Any anchored item counts.', derived: 'NOT human-approved.' },
  summary: {
    means: { native: { 'span:context_coverage': { mean: 0.5, n: 24 }, 'approved:MRR@32': { mean: 0.61, n: 24 } }, 'lc-window': { 'span:context_coverage': { mean: 0.4, n: 20 } }, 'lc-ingest': { 'derived:derived_recall@5': { mean: 0.2, n: 20 } } },
    latency: { native: { n: 30, p50_ms: 380, p95_ms: 520, mean_ms: 400 }, 'lc-window': { n: 30, p50_ms: 90, p95_ms: null, mean_ms: 95 } },
    matched: { cases: ['identifier-01', 'identifier-02'], means: { native: { 'span:context_coverage': { mean: 0.25, n: 19 }, 'approved:MRR@32': { mean: 0.6, n: 19 } }, 'lc-window': { 'span:context_coverage': { mean: 0.75, n: 19 } } } },
  },
  comparisons: [{ metric: 'span:context_coverage', baseline: 'native', candidate: 'lc-window', n: 24, mean_delta: -0.0486, wins: 2, losses: 3, ties: 19, bootstrap_95: [-0.2014, 0.0972] }],
}
export const labCase: CaseRecord = { case_id: 'identifier-01', pipeline: 'native', outcome: 'success', targets_available: true, timings_ms: [382.46, 401], steps: nativeSteps, tiers: { span: { 'evidence_coverage@5': 0.5 } },
  metrics_raw: { context: { denominator: 2, satisfied: ['r1'], missing: ['r2'] } }, observations: { context: [{ locator: 'app/orders/service.py', span: { start_line: 41, end_line: 44 } }] } }
export const labLoaders: LoaderReport = {
  summary: {
    'llamaindex.reader_default': { files_loaded: 3, symlink_escape_followed: true, secret_bait_files_loaded: ['notes/token.md'], loaded_but_buildlens_excluded_or_rejected: ['linked/escape.txt', 'notes/token.md'], absolute_paths_exposed: true, errors: [] },
    'langchain.directory_default': { files_loaded: 0, symlink_escape_followed: false, secret_bait_files_loaded: [], loaded_but_buildlens_excluded_or_rejected: [], absolute_paths_exposed: false, errors: ['LAB_WORKER_CRASHED'] },
  },
  rows: [
    { path: 'app/billing.py', buildlens: { outcome: 'processed', reasons: [] }, 'llamaindex.reader_default': { loaded: true }, 'langchain.directory_default': { loaded: false } },
    { path: 'linked/escape.txt', buildlens: { outcome: 'excluded', reasons: ['symlink_not_followed'] }, 'llamaindex.reader_default': { loaded: true, contains_canary: true }, 'langchain.directory_default': { loaded: false } },
    { path: 'linked', buildlens: { outcome: 'not_file' } },
  ],
}

export const session: OperatorSession = { project: PROJECT, csrf: 'csrf-1', expires_in_seconds: 3600 }
export const buildRun: BuildRun = {
  generation: 2, status: 'approval_required', checkpoint: 'a'.repeat(64), checkpoints: ['a'.repeat(64)], active_task: null, pending_request: null,
  tasks: [{ id: 'add-idempotency-key', prerequisites: [], status: 'pending', checkpoint: null }], used: { edit_batches: 0 }, agent: null,
  grant: {
    project: PROJECT, run: RUN, plan: PLAN, revision: 'revision-1', revision_digest: 'd'.repeat(64), strategy: 'idempotency-key', baseline: 'a'.repeat(64),
    scope: { paths: ['app/orders/service.py'], directories: ['tests/orders'], protected: ['migrations/env.py'], effects: ['replace', 'create'] },
    budget: { profile: 'small', work: { edit_batches: 6, repair_attempts_per_failure: 2 }, vm: { vcpus: 2, memory_mib: 2048, writable_disk_mib: 8192 } },
  },
}
export const obligations: ObligationView = {
  generation: 2, checkpoint: 'a'.repeat(64),
  obligations: [{ id: 'o1', property: 'duplicate requests return the first order', target: 'POST /api/orders', setup: 'two identical requests', expected: 'one row', mandatory: true, critical: true, required_tier: 3, outcome: 'unresolved' }],
}

export const CHAT = '88888888-8888-4888-8888-888888888888'
export const chat: Chat = {
  id: CHAT, title: investigation.intent.question, created_at: at, updated_at: at, turns: [{
    id: investigationId, message: investigation.intent.question, mode: 'auto', kind: 'investigation', record: investigationId, created_at: at,
    detail: { snapshot: snapshot.id, locators: [], names: ['create_order'], profile: 'local' },
  }],
}
export const chatSummary: ChatSummary = { ...chat, turns: chat.turns.map(({ kind, record }) => ({ kind, record })) }
