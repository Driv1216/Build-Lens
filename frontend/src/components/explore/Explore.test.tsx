import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import type { Entity, EntityPage } from '../../api/semantic'
import { ENTITY, PROJECT, entity, interpretation } from '../../test/data'
import { address, renderApp } from '../../test/render'
import { refuse, type StubRequest } from '../../test/server'

const root = `/p/${PROJECT}/explore`
const S = '/projects/:project/snapshots/:snapshot/semantic'
const opened = `${root}?entity=${encodeURIComponent(ENTITY)}`
const named = (name: string, over: Partial<Entity> = {}): Entity => ({ ...entity.entity, entity_key: `symbol:${name}`, name, qualified_name: name, ...over })
const page = (items: Entity[], total: number, offset = 0): EntityPage => ({ run_id: 'run-catalog', freshness_reasons: [], items, total, offset, limit: 200 })

describe('entity list', () => {
  it('never appends a page that belongs to another filter', async () => {
    let release: (value: unknown) => void = () => undefined
    renderApp(root, { [`GET ${S}/entities`]: ({ query }: StubRequest) => {
      if (query.get('kind') === 'hook') return page([named('useOrders')], 1)
      if (query.get('offset') !== '0') return new Promise(resolve => { release = resolve })
      return page([named('first')], 2)
    } })
    await userEvent.click(await screen.findByRole('button', { name: 'Load more' }))
    await userEvent.selectOptions(screen.getByLabelText('Kind'), 'hook')
    expect(await screen.findByText('useOrders')).toBeInTheDocument()
    release(page([named('late')], 2, 1))
    await waitFor(() => expect(address()).toContain('kind=hook'))
    expect(screen.queryByText('late')).toBeNull()
    expect(screen.queryByText('first')).toBeNull()
  })

  it('keeps the list and offers a retry when the next page fails', async () => {
    let fail = true
    renderApp(root, { [`GET ${S}/entities`]: ({ query }: StubRequest) => query.get('offset') === '0' ? page([named('first')], 2) : fail ? refuse(500, 'BROKEN') : page([named('second')], 2, 1) })
    await userEvent.click(await screen.findByRole('button', { name: 'Load more' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('The next entities could not be read.')
    fail = false
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText('second')).toBeInTheDocument()
    expect(screen.getByText('first')).toBeInTheDocument()
  })

  it('leads to Readiness when the catalog is missing, instead of loading forever', async () => {
    renderApp(root, { [`GET ${S}/entities`]: refuse(409, 'SEMANTIC_CATALOG_REQUIRED', { message: 'Build a semantic catalog first.' }) })
    expect(await screen.findByRole('link', { name: 'Build it from Readiness' })).toHaveAttribute('href', `/p/${PROJECT}`)
    expect(screen.queryByText('Loading entities…')).toBeNull()
  })

  it('shows languages that were not read as a gap, also when nothing matches', async () => {
    renderApp(`${root}?q=nothing`, { [`GET ${S}/entities`]: page([], 0) })
    const gaps = await screen.findByRole('complementary', { name: 'Coverage gaps' })
    expect(gaps).toHaveTextContent('12 files list declarations only, without imports or references: Go 9, Shell 3.')
    expect(gaps).toHaveTextContent('2 files were not analysed, because the language is not supported: Kotlin 2.')
    expect(screen.getByText('Some files were not fully read, so this does not show that nothing exists.')).toBeInTheDocument()
  })
})

describe('one entity', () => {
  it('opens a fact as an exhibit held in the address, and closes it with Escape', async () => {
    renderApp(opened)
    await userEvent.click(await screen.findByRole('button', { name: /^E1, exhibit/ }))
    const title = await screen.findByRole('heading', { name: 'Exhibit 1' })
    expect(title).toHaveFocus()
    expect(address()).toContain('evidence=fact')
    const rail = title.closest('.rail-body') as HTMLElement
    expect(rail).toHaveTextContent('Observed')
    expect(rail).toHaveTextContent('Current for this snapshot')
    expect(rail).toHaveTextContent('#12 (latest)')
    expect(within(rail).getByText('return order', { exact: false }).closest('li')).toHaveClass('cited')
    await userEvent.keyboard('{Escape}')
    await waitFor(() => expect(address()).not.toContain('evidence='))
    expect(screen.getByRole('button', { name: /^E1, exhibit/ })).toHaveFocus()
  })

  it('names the unmet check of a pattern instead of calling it a fact', async () => {
    renderApp(`${opened}&evidence=fact%3A${'2'.repeat(16)}`)
    const rail = (await screen.findByRole('heading', { name: 'Exhibit 2' })).closest('.rail-body')
    expect(rail).toHaveTextContent('Inferred')
    expect(rail).toHaveTextContent('The check “session import” is not met.')
  })

  it('gives contradictions the same place as support, inside labelled model text', async () => {
    renderApp(`${opened}&tab=interpretation`, { [`GET ${S}/entities/:entity/interpretation`]: interpretation })
    const against = (await screen.findByRole('heading', { name: 'Contradicted by parsed facts' })).parentElement!
    const support = screen.getByRole('heading', { name: 'Cited' }).parentElement!
    expect(support.parentElement).toBe(against.parentElement)
    expect(against).toHaveTextContent('The method is asynchronous.')
    expect(against.closest('.model-text')).toHaveTextContent('Model interpretation')
  })

  it('says relations are unknown for a language that is not resolved', async () => {
    renderApp(`${opened}&tab=relations`, { [`GET ${S}/entities/:entity`]: { ...entity, entity: named('main', { entity_key: ENTITY, language: 'Go', limitations: ['SYNTAX_ONLY'] }) } })
    expect(await screen.findAllByText('Not known. References are not read for this language.')).toHaveLength(2)
    expect(screen.getByText('Only declaration names, nesting and lines are read for this language. Imports, references and calls are not.')).toBeInTheDocument()
  })

  it('withholds source that failed verification', async () => {
    renderApp(`${opened}&tab=source`, { [`GET ${S}/entities/:entity`]: { ...entity, evidence: [{ ...entity.evidence[0], verified: false, content: null }] } })
    expect(await screen.findByRole('alert')).toHaveTextContent('Lines 41–44 failed verification, so their text is withheld.')
  })
})

describe('asking a model', () => {
  const plan = {
    plan_id: 'plan-1', plan_digest: 'd'.repeat(64), issued_at: '2026-12-20T10:00:00Z', expires_at: '2026-12-20T10:30:00Z', mode: 'generate', provider_config: {}, sharing_class: 'cloud',
    retention_note: 'The provider keeps requests for 30 days.', caps: { max_outbound_requests: 2, deadline_seconds: 300 }, totals: {}, run_id: null,
    contributing_locators: [{ locator: 'app/orders/service.py', role: 'own_source', bytes: 400 }, { locator: 'app/orders/models.py', role: 'neighbor_facts', bytes: 58 }],
    items: [{ ordinal: 0, entity_key: ENTITY, disposition: 'generate', reason: null, context_coverage: 'full', request_digest: 'r'.repeat(64), request_bytes: 3800, contributing_locators: [], reuse_interpretation_id: null, reuse_profile_digest: null, reuse_provider: null, reuse_returned_model: null }],
  }
  it('prepares without sending, lists every file, and sends only the approved digest', async () => {
    const { server } = renderApp(`${opened}&tab=interpretation`, {
      'GET /semantic-generation': { enabled: true, provider: 'gemini', model: 'stub', sharing_class: 'cloud', retention_note: 'The provider keeps requests for 30 days.', generator_profile_digest: 'p', status: {}, caps: {} },
      [`POST ${S}/generation/plan`]: plan,
      [`POST ${S}/generation`]: { run_id: 'r1', state: 'partial', attempts_started: 1, totals: {}, diagnostics: [], attempts: [{ attempt_id: 'a', entity_key: ENTITY, attempt_no: 1, outcome: 'rejected', returned_model: 'stub', rejection_codes: ['CITATION_MISMATCH'], late_receipts: 0 }] },
    })
    await userEvent.click(await screen.findByRole('button', { name: 'Prepare a request' }))
    const sheet = await screen.findByRole('dialog', { name: 'Send this source to a model' })
    expect(sheet).toHaveTextContent('app/orders/models.py neighbor facts, 58 bytes')
    expect(server.called('POST', /\/generation$/)).toHaveLength(0)
    await userEvent.click(within(sheet).getByRole('button', { name: 'Send this request' }))
    expect(await screen.findByText('A quotation does not match the stored source.')).toBeInTheDocument()
    expect(server.called('POST', /\/generation$/).map(call => call.body)).toEqual([{ plan_id: 'plan-1', plan_digest: 'd'.repeat(64), confirm: true }])
  })
})
