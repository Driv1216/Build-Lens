/** One small invented repository, used by every stub. Types keep it in step with the API modules. */
import type { BuildRun, ObligationView, OperatorSession } from '../api/build'
import type { EntryPage, FlowStatus, FlowTrace, TraceStep } from '../api/flow'
import type { Job, Ledger, LedgerStage, PipelinePlan, PipelineStageId, SnapshotSummary } from '../api/jobs'
import type { PlanState } from '../api/planning'
import type { Project } from '../api/projects'
import type { Entity, EntityDetail, EntityPage } from '../api/semantic'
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

const flowRun = { run_id: 'run-flow', revision: 3, outcome: 'complete' as const, graph_digest: 'g'.repeat(64), coverage: {}, failure_code: null, superseded: false, contract: {} }
export const flowStatus: FlowStatus = { latest_attempt: flowRun, active_run: flowRun, freshness: 'fresh', freshness_reasons: [], inputs_ready: true }
export const flowEntries: EntryPage = {
  run_id: 'run-flow', freshness_reasons: [], mode: null, total: 2, items: [
    { key: ENTRY, kind: 'http_endpoint', label: 'POST /api/orders', locator: 'app/orders/routes.py', target: 'scope:create', tier: 'derived', conditions: [] },
    { key: 'entry:http:GET:/api/orders', kind: 'http_endpoint', label: 'GET /api/orders', locator: 'app/orders/routes.py', target: 'scope:list', tier: 'derived', conditions: [] },
  ],
}
const step = (id: string, from: string, to: string, relation: string, over: Partial<TraceStep> = {}): TraceStep => ({
  id, from, to, relation, edge: `${from}>${to}`, family: 'invocation', resolution: { tier: 'derived', rule: 'py-call-resolution.v1', conditions: [] },
  reachability: { verdict: 'reachable_in_model' }, path_condition: { terms: [], approximate: false },
  feasibility: { verdict: 'consistent_in_fragment', fragment: 'flow-feasibility.v1', assumptions: [] }, attributes: {}, lane: 'main', evidence: ['e'.repeat(64)], ...over,
})
const hop = (id: string, label: string, depth: number, layer: string) => ({ id, node: `n:${id}`, kind: 'scope', label, locator: 'app/orders/service.py', context: null, depth, lane: 'main', layer, identity: null })
export const trace: FlowTrace = {
  contract: 'flow-trace.v2', direction: 'forward', status: 'complete',
  hops: [hop('H0', 'POST /api/orders', 0, 'Entry'), hop('H1', 'create_order', 1, 'Route'), hop('H2', 'OrderService.create_order', 2, 'Service')],
  steps: [step('S0', 'H0', 'H1', 'handled_by'), step('S1', 'H1', 'H2', 'calls', { line: 22, resolution: { tier: 'inferred', rule: 'receiver-type.v1', conditions: ['RECEIVER_FROM_ANNOTATION'] } })],
  segments: [], lanes: [{ id: 'main', order: 'SEQUENTIAL_BY_CFG_WITHIN_A_SCOPE' }], gaps: [], boundaries: [], caveats: [], path_tier: 'inferred', effects: [], absence: [], levels: {},
  run_id: 'run-flow', graph_digest: 'g'.repeat(64), query: {}, verification: 'verified', trace_digest: 't'.repeat(64), freshness_reasons: [],
}

export const planSummary = { id: PLAN, objective: 'Reject duplicate orders without breaking existing clients', snapshot_id: snapshot.id, status: 'published', parent: null }
export const plan: PlanState = {
  id: PLAN, status: 'draft', active: false, parent: null, provider_enabled: false, candidates: [], provider_activity: [],
  intent: { snapshot_id: snapshot.id, objective: planSummary.objective, requirements: [{ id: 'r1', text: 'Existing clients keep working', hard: true, family: 'api' }], constraints: [], locators: ['app/orders/service.py'], symbols: [] },
  evidence: [], draft: { recommended: null, strategies: [], assumptions: [], decisions: [] }, assertions: [], order: {}, checks: [], obligations: [], gaps: [], analysis: [], receipts: [],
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
