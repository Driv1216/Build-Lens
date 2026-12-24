import type { ArchitectureStatus } from '../api/architecture'
import type { EmbeddingStatus } from '../api/embeddings'
import type { FlowEvidenceStatus, FlowStatus } from '../api/flow'
import type { Ledger, LedgerStage, PipelineStageId, WaitingReason } from '../api/jobs'
import type { ProcessingStatus } from '../api/processing'
import type { CatalogStatus } from '../api/semantic'
import type { Snapshot } from '../api/snapshots'
import type { Structure } from '../api/structure'

/** The server's stage names. */
export type StageId = PipelineStageId
export type StageState = 'ready' | 'stale' | 'missing' | 'running' | 'blocked' | 'failed' | 'optional' | 'unknown'
export type StructureStatus = { latest_attempt: Structure | null; active_run: Structure | null }

/** The server's answers. `undefined` means not loaded; null means the server has none. */
export type Statuses = {
  snapshot?: Snapshot | null
  structure?: StructureStatus
  processing?: ProcessingStatus
  catalog?: CatalogStatus
  flow_evidence?: FlowEvidenceStatus
  embeddings?: EmbeddingStatus
  architecture?: ArchitectureStatus
  flow?: FlowStatus
}
export type Stage = {
  id: StageId
  state: StageState
  /** What is recorded, in the server's numbers. */
  detail: string
  /** Why a stale stage is stale, as reported. */
  reasons: string[]
  waitingFor: StageId[]
  completedAt: string | null
  /** An unfinished background job for this stage. */
  waitingReason: WaitingReason | null
}
export type Readiness = {
  stages: Stage[]
  /** The first stage in dependency order that needs a run and can run now. */
  next: StageId | null
  /** Every stage has an answer. */
  settled: boolean
}

export const STAGES: Record<StageId, { label: string; action: string; doing: string; why: string; needs: StageId[] }> = {
  snapshot: { label: 'Snapshot', action: 'Take a snapshot', doing: 'Reading the repository', needs: [],
    why: 'Everything else describes one recorded state of the repository.' },
  structure: { label: 'Structure', action: 'Analyse structure', doing: 'Analysing source files', needs: ['snapshot'],
    why: 'Parses declarations and imports. No source is executed.' },
  processing: { label: 'Content', action: 'Process content', doing: 'Processing artifacts', needs: ['structure'],
    why: 'Splits files into citable parts, so search and answers can point at exact lines.' },
  catalog: { label: 'Catalog', action: 'Build the catalog', doing: 'Building the catalog', needs: ['processing'],
    why: 'Records entities and facts from stored structure and content.' },
  flow_evidence: { label: 'Flow evidence', action: 'Extract flow evidence', doing: 'Extracting flow evidence', needs: ['processing'],
    why: 'Reads calls and branches from the source once.' },
  embeddings: { label: 'Embeddings', action: 'Prepare embeddings', doing: 'Preparing embeddings', needs: ['processing'],
    why: 'Adds semantic and hybrid search. Exact and lexical search work without it.' },
  architecture: { label: 'Architecture', action: 'Build the architecture model', doing: 'Building the architecture model', needs: ['catalog'],
    why: 'Projects modules, dependencies and API connections from the catalog.' },
  flow: { label: 'Flow', action: 'Build the flow model', doing: 'Building the flow model', needs: ['architecture', 'flow_evidence'],
    why: 'Joins flow evidence and architecture into traces you can follow.' },
}
export const STAGE_ORDER = Object.keys(STAGES) as StageId[]
/** Embeddings are optional and slow, so they are only suggested once the rest is ready. */
const NEXT_ORDER = [...STAGE_ORDER.filter(id => id !== 'embeddings'), 'embeddings'] as StageId[]

type Own = { state: StageState; detail: string; reasons?: string[] }
type Attempt = { outcome: string; revision: number; superseded?: boolean }
const count = (value: number, noun: string) => `${value.toLocaleString()} ${noun}${value === 1 ? '' : 's'}`
const run = (attempt: Attempt) => `run #${attempt.revision}${attempt.outcome === 'partial' ? ', partial' : ''}`

/** A run that publishes with `freshness`. A newer failed attempt never hides a usable older run. */
function published(status: { active_run: Attempt | null; latest_attempt: Attempt | null } | undefined, freshness: string | undefined, reasons: string[] | undefined): Own {
  if (!status) return { state: 'unknown', detail: '' }
  const failed = status.latest_attempt?.outcome === 'failed'
  if (!status.active_run) {
    return failed ? { state: 'failed', detail: `Run #${status.latest_attempt!.revision} failed. Nothing was published.` }
      : { state: 'missing', detail: 'Not built' }
  }
  const later = failed && status.latest_attempt!.revision > status.active_run.revision ? `; the later run #${status.latest_attempt!.revision} failed` : ''
  const detail = `From ${run(status.active_run)}${later}`
  return freshness === 'stale' ? { state: 'stale', detail, reasons: reasons?.map(reasonText) } : { state: 'ready', detail }
}

function own(id: StageId, input: Statuses): Own {
  switch (id) {
    case 'snapshot': {
      const value = input.snapshot
      if (value === undefined) return { state: 'unknown', detail: '' }
      if (value === null) return { state: 'missing', detail: 'None taken' }
      const files = count(value.summary.included_regular_files, 'file')
      return { state: 'ready', detail: `#${value.sequence}, ${value.scan_status === 'partial' ? 'partial' : 'complete'} · ${files}${value.warnings.length ? ` · ${count(value.warnings.length, 'warning')}` : ''}` }
    }
    case 'structure': {
      const value = published(input.structure, 'fresh', [])
      const summary = input.structure?.active_run?.summary
      if (input.structure?.active_run?.quarantined) return { state: 'stale', detail: value.detail, reasons: ['The published run is quarantined.'] }
      if (!summary || value.state !== 'ready') return value
      return { ...value, detail: `${count(summary.symbols, 'declaration')} in ${count(summary.modules, 'module')}${summary.failed ? ` · ${count(summary.failed, 'file')} not parsed` : ''}` }
    }
    case 'processing': return published(input.processing, input.processing?.active_freshness, input.processing?.freshness_reasons)
    case 'catalog': return published(input.catalog, input.catalog?.freshness, input.catalog?.freshness_reasons)
    case 'flow_evidence': return published(input.flow_evidence, input.flow_evidence?.freshness, input.flow_evidence?.freshness_reasons)
    case 'architecture': return published(input.architecture, input.architecture?.freshness, input.architecture?.freshness_reasons)
    case 'flow': return published(input.flow, input.flow?.freshness, input.flow?.freshness_reasons)
    case 'embeddings': {
      const value = input.embeddings
      if (!value) return { state: 'unknown', detail: '' }
      if (value.prepared) return { state: 'ready', detail: `${count(value.active_run?.chunk_count ?? 0, 'part')} embedded` }
      if (!value.model.available) return { state: 'optional', detail: 'Model not installed (optional)' }
      if (value.latest_attempt?.outcome === 'failed') return { state: 'failed', detail: `Run #${value.latest_attempt.revision} failed (optional)` }
      return value.active_run ? { state: 'stale', detail: 'Made from older content (optional)', reasons: value.freshness_reasons.map(reasonText) }
        : { state: 'missing', detail: 'Not prepared (optional)' }
    }
  }
}

/**
 * Where each stage of one snapshot stands, and the one thing worth doing next. Pure: it only
 * restates server answers. There is no score, because nothing here measures one.
 */
export function readiness(input: Statuses, running: ReadonlySet<StageId> = new Set()): Readiness {
  const found = new Map<StageId, Stage>()
  for (const id of STAGE_ORDER) {
    const value = input.snapshot === null && id !== 'snapshot' ? { state: 'missing' as const, detail: 'Not built' } : own(id, input)
    const waitingFor = STAGES[id].needs.filter(need => found.get(need)?.state !== 'ready')
    const usable = value.state === 'ready' || value.state === 'optional' || value.state === 'unknown'
    const state: StageState = running.has(id) ? 'running' : !usable && waitingFor.length ? 'blocked' : value.state
    found.set(id, { id, state, detail: value.detail, reasons: value.reasons ?? [], waitingFor: state === 'blocked' ? waitingFor : [], completedAt: null, waitingReason: null })
  }
  return conclude(found)
}

function conclude(found: Map<StageId, Stage>): Readiness {
  const stages = STAGE_ORDER.map(id => found.get(id)!)
  const settled = stages.every(stage => stage.state !== 'unknown')
  const actionable = NEXT_ORDER.find(id => ['stale', 'missing', 'failed'].includes(found.get(id)!.state)) ?? null
  // An unloaded earlier stage could be the real next step: wait for it instead of guessing.
  const unknownFirst = NEXT_ORDER.find(id => ['stale', 'missing', 'failed', 'unknown'].includes(found.get(id)!.state))
  return { stages, next: actionable === unknownFirst ? actionable : null, settled }
}

const GAP_WORDS: Record<string, string> = { failed: 'failed', skipped: 'skipped', unavailable: 'unavailable' }

function ledgerDetail(entry: LedgerStage, ledger: Ledger): string {
  const gaps = Object.entries(entry.gaps).map(([name, value]) => `${value.toLocaleString()} ${GAP_WORDS[name] ?? name.replaceAll('_', ' ')}`)
  if (entry.stage === 'snapshot') {
    if (!ledger.snapshot) return 'None taken'
    return [`#${ledger.snapshot.sequence}, ${ledger.snapshot.scan_status}`, ...gaps].join(' · ')
  }
  if (entry.stage === 'embeddings' && entry.reasons.includes('EMBEDDING_MODEL_UNAVAILABLE')) return 'Model not installed (optional)'
  const base = entry.run_id === null ? (entry.outcome === 'failed' ? 'The last run failed. Nothing was published.' : 'Not built')
    : entry.outcome === 'partial' ? 'Partial' : entry.outcome === 'failed' ? 'The last run failed' : 'Complete'
  return [entry.optional ? `${base} (optional)` : base, ...gaps].join(' · ')
}

/** The same model from the server's ledger, which covers the latest snapshot and knows about jobs. */
export function fromLedger(ledger: Ledger, running: ReadonlySet<StageId> = new Set()): Readiness {
  const found = new Map<StageId, Stage>()
  const active = new Set([...running, ...ledger.stages.filter(entry => entry.job).map(entry => entry.stage)])
  for (const entry of ledger.stages) {
    const waitingFor = [...new Set([...entry.waiting_on, ...entry.requires.filter(id => active.has(id))])]
    let state: StageState = entry.state === 'fresh' ? 'ready' : entry.state
    if (state !== 'ready' && waitingFor.length) state = 'blocked'
    if (state === 'missing' && entry.outcome === 'failed') state = 'failed'
    if (entry.optional && (state === 'blocked' || entry.reasons.includes('EMBEDDING_MODEL_UNAVAILABLE'))) state = 'optional'
    if (active.has(entry.stage)) state = 'running'
    found.set(entry.stage, {
      id: entry.stage, state, detail: ledgerDetail(entry, ledger),
      reasons: entry.state === 'fresh' ? [] : entry.reasons.filter(code => code !== 'EMBEDDING_MODEL_UNAVAILABLE').map(reasonText),
      waitingFor: state === 'blocked' ? waitingFor : [],
      completedAt: entry.completed_at, waitingReason: entry.job?.waiting_reason ?? null,
    })
  }
  return conclude(found)
}

/** Reason codes in words. The code stays recognisable for a search in the documentation. */
export function reasonText(code: string): string {
  if (!/^[A-Z][A-Z0-9_]+$/.test(code)) return code
  const words = code.replaceAll('_', ' ').toLowerCase()
  return words.charAt(0).toUpperCase() + words.slice(1)
}
