import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it } from 'vitest'
import type { FlowTrace } from '../../api/flow'
import { flowStatus, PROJECT, trace } from '../../test/data'
import { address, renderApp } from '../../test/render'
import { refuse, type StubRoutes } from '../../test/server'
import { laneLayout } from './lanes'

const base = '/projects/:project/snapshots/:snapshot/flow'
const at = (query = '') => `/p/${PROJECT}/flows?entry=entry%3Aa${query}`
const TRACE = `GET ${base}/trace`
const show = (query = '', routes: StubRoutes = {}) => renderApp(at(query), routes)

const exhibit = async (number: number) => (await screen.findByRole('heading', { name: `Exhibit ${number}` })).closest<HTMLElement>('.rail-body')!

it('opens a step as an exhibit with its four verdicts apart and the cited line marked', async () => {
  show()
  fireEvent.click(await screen.findByRole('button', { name: 'E3, exhibit from app/orders/service.py line 43' }))
  expect(address()).toContain('evidence=S2')
  const rail = await exhibit(3)
  expect(within(rail).getByText('Derived')).toBeInTheDocument()
  expect(within(rail).getByText('Reachable in the code model.')).toBeInTheDocument()
  expect(within(rail).getByText('No condition from the entry to here.')).toBeInTheDocument()
  expect(within(rail).getByText(/could be compared do not contradict each other/)).toBeInTheDocument()
  expect(within(rail).getByText(/not a recorded run/)).toBeInTheDocument()
  await waitFor(() => expect(rail.querySelector('li.cited')).toHaveTextContent('self.session.add(order)'))
})

it('opens an exhibit from an older ?step= link and closes it', async () => {
  show('&step=S1')
  expect(await exhibit(2)).toHaveTextContent('type annotation')
  fireEvent.click(screen.getByRole('button', { name: /^E2,/ }))
  await waitFor(() => expect(address()).not.toContain('step='))
})

it('says where the trail ends, in sentences', async () => {
  show()
  const limits = await screen.findByRole('complementary', { name: 'Limits of this trace' })
  expect(limits).toHaveTextContent('1 place where the trail ends')
  expect(limits).toHaveTextContent('A call could not be followed. The object the method is called on has no known class.')
  expect(screen.queryByText('RECEIVER_TYPE_UNKNOWN')).not.toBeInTheDocument()
})

it('states absence of callers only when the coverage allows it', async () => {
  show('&direction=backward', { [TRACE]: { ...trace, direction: 'backward', absence: [{ hop: 'H1', verdict: 'ABSENCE_NOT_DETERMINABLE', reasons: ['COVERAGE_INCOMPLETE'] }] } satisfies FlowTrace })
  expect(await screen.findByText(/cannot be determined\. Some files were not read for flow evidence\./)).toBeInTheDocument()
})

it('hides contradicting steps only as a filter and keeps the numbering', async () => {
  const steps = trace.steps.map(step => step.id === 'S1' ? { ...step, feasibility: { ...step.feasibility, verdict: 'refuted_in_fragment' as const } } : step)
  show('', { [TRACE]: { ...trace, steps } })
  expect(await screen.findByText('Conditions contradict')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('checkbox', { name: /Hide steps/ }))
  expect(await screen.findByText(/1 step is hidden by the filter/)).toBeInTheDocument()
  expect(screen.queryByText('Conditions contradict')).not.toBeInTheDocument()
  expect(screen.getAllByRole('button', { name: /^E3,/ }).length).toBeGreaterThan(0)
})

it('lists the steps of the lane diagram for the keyboard', async () => {
  show('&view=lanes')
  const lane = (await screen.findByRole('heading', { name: 'fastapi_background' })).closest('section')!
  expect(lane).toHaveTextContent('Order against the other lanes is not known.')
  act(() => within(lane).getByRole('button', { name: /^E7,/ }).focus())
  await userEvent.keyboard('{Enter}')
  expect(await exhibit(7)).toBeInTheDocument()
})

it('never draws two hops of a lane on the same spot', () => {
  const crowd = Array.from({ length: 6 }, (_, index) => ({ ...trace.hops[1], id: `X${index}` }))
  const steps = crowd.map((hop, index) => ({ ...trace.steps[0], id: `T${index}`, to: hop.id }))
  const { places } = laneLayout({ ...trace, hops: [trace.hops[0], ...crowd], steps })
  expect(new Set([...places.values()].map(place => `${place.x}:${place.y}`)).size).toBe(7)
})

it('shows responses, the client continuation and the commit position', async () => {
  show('&view=responses')
  expect(await screen.findByRole('table', { name: 'HTTP responses on this trace' })).toHaveTextContent('409 (raise)')
  expect(screen.getByText('The client may see success before the commit')).toBeInTheDocument()
})

it('states the condition of a guarded step', async () => {
  show('&view=branches')
  expect(await screen.findByText('Only if duplicate is truthy.')).toBeInTheDocument()
})

it('proposes candidates and selects none', async () => {
  const { server } = renderApp(`/p/${PROJECT}/flows`, { [`GET ${base}/entries`]: ({ query }: { query: URLSearchParams }) => query.get('q')
    ? { run_id: 'r', freshness_reasons: [], mode: 'lexical', total: 1, items: [{ key: 'entry:a', kind: 'http_endpoint', label: 'POST /found', locator: 'app/a.py', target: null, tier: 'derived', conditions: [], reason: { hit_rank: 1, chunk_locator: 'app/a.py', matched_scope: 's', distance: 2 } }] }
    : { run_id: 'r', freshness_reasons: [], mode: null, total: 0, items: [] } })
  expect(await screen.findByText(/None of this kind were found/)).toBeInTheDocument()
  await userEvent.type(screen.getByLabelText('Describe a flow'), 'create order{Enter}')
  const found = await screen.findByRole('button', { name: /POST \/found/ })
  expect(found).toHaveTextContent('Match 1 in app/a.py, 2 calls away')
  expect(server.called('GET', /\/flow\/trace$/)).toHaveLength(0)
  fireEvent.click(found)
  await waitFor(() => expect(server.called('GET', /\/flow\/trace$/)).toHaveLength(1))
})

it('shows no trace when verification fails or the model is out of date', async () => {
  const failed = show('', { [TRACE]: refuse(409, 'FLOW_INTEGRITY_FAILED', { message: 'Flow model verification failed.' }) })
  expect(await screen.findByText('Flow model verification failed.')).toBeInTheDocument()
  expect(screen.queryByRole('tablist', { name: 'Trace' })).not.toBeInTheDocument()
  failed.unmount()
  show('', { [`GET ${base}`]: { ...flowStatus, freshness: 'stale', freshness_reasons: ['STRUCTURAL_AUTHORITY_CHANGED'] } })
  expect(await screen.findByText('The flow model is out of date.')).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'Rebuild it from Readiness' })).toHaveAttribute('href', `/p/${PROJECT}`)
})

it('never shows one entry’s trace under another', async () => {
  let release: (value: unknown) => void = () => undefined
  show('', { [TRACE]: ({ query }: { query: URLSearchParams }) => query.get('entry') === 'entry:a' ? trace : new Promise(resolve => { release = resolve }) })
  expect((await screen.findAllByText('Session.add')).length).toBe(1)
  fireEvent.click(screen.getByRole('button', { name: /GET \/api\/orders/ }))
  expect(screen.queryByText('Session.add')).not.toBeInTheDocument()
  await waitFor(() => expect(screen.getByText('Following the calls…')).toBeInTheDocument())
  await act(async () => release({ ...trace, hops: trace.hops.map(hop => hop.id === 'H3' ? { ...hop, label: 'Session.scalars' } : hop) }))
  expect(await screen.findByText('Session.scalars')).toBeInTheDocument()
})

const config = { enabled: true, provider: 'local', model: 'stub', sharing_class: 'loopback', retention_note: 'Stays on this machine.', status: {}, contract: {} }
const plan = { plan_id: 'p', trace_digest: trace.trace_digest, package_digest: 'a'.repeat(64), request_digest: 'b'.repeat(64), request_bytes: 4321, provider: 'local', model: 'stub', retention_note: 'Stays on this machine.', plan_digest: 'c'.repeat(64), expires_at: '2026-12-24T12:00:00Z', package: { steps: 7, excerpts: 1, truncated: false, caveats: [] }, enabled: true, sent: 0 }
const run = { run_id: 'x', plan_id: 'p', trace_digest: trace.trace_digest, state: 'complete', outcome: 'accepted_with_rejections', returned_model: 'stub', rejection_codes: ['claim1:LEVEL_OVERSTATED'], unknowns: ['What the callback does.'], requests_sent: 1, label: '', claims: [{ ordinal: 0, level: 'path', text: 'The request may add an order.', steps: ['S2'], citations: [], claim_digest: 'e'.repeat(64) }] }
const explain: StubRoutes = {
  [`GET ${base}/traces/:digest`]: { status: 'current', freshness_reasons: [], failures: [], trace_digest: trace.trace_digest, run_id: 'r', query: {} },
  [`GET ${base}/explanations/config`]: config, [`GET ${base}/explanations`]: { items: [], total: 0 },
  [`POST ${base}/explanations/plan`]: plan, [`POST ${base}/explanations`]: run,
}

it('prepares without sending, sends once on approval, and labels the text as a model’s', async () => {
  const { server } = show('&view=explanation', explain)
  fireEvent.click(await screen.findByRole('button', { name: 'Prepare a request' }))
  const sheet = await screen.findByRole('dialog', { name: 'Send this trace to a model' })
  expect(sheet).toHaveTextContent('4,321 bytes')
  expect(server.called('POST', /\/explanations$/)).toHaveLength(0)
  fireEvent.click(within(sheet).getByRole('button', { name: 'Send this request' }))
  const result = await screen.findByRole('region', { name: 'Explanation' })
  expect(within(result).getByText('Model interpretation')).toBeInTheDocument()
  expect(result).toHaveTextContent('1 statement kept, 1 rejected, 1 request sent.')
  expect(result).toHaveTextContent('The statement claims more than the trace shows. (claim 1)')
  expect(server.called('POST', /\/explanations$/)).toHaveLength(1)
})

it('asks to save the trace first, and offers nothing to send when explanations are off', async () => {
  const unsaved = show('&view=explanation', { ...explain, [`GET ${base}/traces/:digest`]: refuse(404, 'FLOW_TRACE_NOT_FOUND') })
  expect(await screen.findByRole('button', { name: 'Save this trace' })).toBeEnabled()
  unsaved.unmount()
  show('&view=explanation', { ...explain, [`GET ${base}/explanations/config`]: { ...config, enabled: false } })
  expect(await screen.findByText(/turned off on this server, so nothing can be sent/)).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Prepare a request' })).not.toBeInTheDocument()
})
