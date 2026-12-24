import { describe, expect, it } from 'vitest'
import { ledger, readyLedger, snapshot, stages } from '../test/data'
import { fromLedger, readiness, reasonText, type StageId, type Statuses } from './readiness'

const run = (outcome = 'complete', revision = 1) => ({ outcome, revision, superseded: false, quarantined: false, chunk_count: 9, summary: { modules: 2, symbols: 5, imports: 1, failed: 0, skipped: 0 } })
const built = { latest_attempt: run(), active_run: run(), freshness: 'fresh', active_freshness: 'fresh', freshness_reasons: [] }
const missing = { latest_attempt: null, active_run: null, freshness: 'none', active_freshness: 'none', freshness_reasons: [] }
const model = (available: boolean) => ({ ...missing, prepared: false, model: { available } })
/** The server's shapes are wider than this function reads, so the fixtures carry only those fields. */
const statuses = (value: Record<string, unknown>) => value as unknown as Statuses
const all = (over: Record<string, unknown> = {}) => statuses({
  snapshot, structure: built, processing: built, catalog: built, flow_evidence: built, architecture: built, flow: built,
  embeddings: { ...built, prepared: true, model: { available: true } }, ...over,
})
const state = (value: ReturnType<typeof readiness>, id: StageId) => value.stages.find(item => item.id === id)

describe('readiness from the stage reads', () => {
  it.each<[string, Statuses, StageId | null]>([
    ['no snapshot', statuses({ snapshot: null }), 'snapshot'],
    ['no structure', all({ structure: missing, processing: missing, catalog: missing, flow_evidence: missing, architecture: missing, flow: missing, embeddings: model(true) }), 'structure'],
    ['stale content', all({ processing: { ...built, active_freshness: 'stale' } }), 'processing'],
    ['no catalog', all({ catalog: missing, architecture: missing, flow: missing }), 'catalog'],
    ['no flow evidence', all({ flow_evidence: missing, flow: missing }), 'flow_evidence'],
    ['only embeddings missing', all({ embeddings: model(true) }), 'embeddings'],
    ['embedding model not installed', all({ embeddings: model(false) }), null],
    ['everything ready', all(), null],
  ])('%s: next is %s', (_name, input, next) => expect(readiness(input).next).toBe(next))

  it('waits for an unread earlier stage instead of guessing', () => {
    const value = readiness(all({ structure: undefined, catalog: missing }))
    expect(value.next).toBeNull()
    expect(value.settled).toBe(false)
  })

  it('says what a blocked stage waits for', () => {
    const value = readiness(all({ catalog: missing, architecture: missing, flow: missing }))
    expect(state(value, 'architecture')).toMatchObject({ state: 'blocked', waitingFor: ['catalog'] })
    expect(state(value, 'flow')).toMatchObject({ state: 'blocked', waitingFor: ['architecture'] })
  })

  it('keeps a usable run when a later attempt failed, and reports the failure', () => {
    const value = readiness(all({ catalog: { ...built, latest_attempt: run('failed', 2) } }))
    expect(state(value, 'catalog')).toMatchObject({ state: 'ready', detail: 'From run #1; the later run #2 failed' })
    expect(state(readiness(all({ catalog: { ...missing, latest_attempt: run('failed') } })), 'catalog')?.state).toBe('failed')
  })

  it('shows a stage this tab started as running', () => {
    expect(state(readiness(all(), new Set<StageId>(['catalog'])), 'catalog')?.state).toBe('running')
  })
})

describe('readiness from the ledger', () => {
  it('recommends the first stale stage that can run and leaves the rest waiting', () => {
    const value = fromLedger(ledger)
    expect(value.next).toBe('catalog')
    expect(state(value, 'architecture')).toMatchObject({ state: 'blocked', waitingFor: ['catalog'] })
    expect(state(value, 'embeddings')).toMatchObject({ state: 'optional', detail: 'Model not installed (optional)' })
    expect(state(value, 'structure')).toMatchObject({ state: 'ready', detail: 'Partial · 2 failed' })
    expect(state(value, 'catalog')?.reasons).toEqual(['Processing authority changed'])
  })

  it('holds back what depends on a running stage', () => {
    const value = fromLedger({ ...ledger, stages: stages({ processing: { state: 'stale' }, catalog: { state: 'stale' } }) }, new Set<StageId>(['processing']))
    expect(state(value, 'catalog')).toMatchObject({ state: 'blocked', waitingFor: ['processing'] })
  })

  it('has nothing to recommend when everything is fresh', () => {
    expect(fromLedger(readyLedger)).toMatchObject({ next: null, settled: true })
  })

  it('shows an unfinished job, with why it waits', () => {
    const value = fromLedger({ ...ledger, stages: stages({ catalog: { state: 'missing', job: { id: 'j', state: 'ready', waiting_reason: 'no_worker' } } }) })
    expect(state(value, 'catalog')).toMatchObject({ state: 'running', waitingReason: 'no_worker' })
  })
})

it('puts reason codes into words and leaves sentences alone', () => {
  expect(reasonText('CATALOG_AUTHORITY_CHANGED')).toBe('Catalog authority changed')
  expect(reasonText('Already a sentence.')).toBe('Already a sentence.')
})
