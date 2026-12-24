import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { expect, it } from 'vitest'
import type { ProbeResponse } from '../../api/lab'
import { labManifest, labProbe, labScores, PROJECT, snapshot } from '../../test/data'
import { address, renderApp } from '../../test/render'
import { refuse, type StubRoutes } from '../../test/server'

const show = (path = '', routes: StubRoutes = {}) => renderApp(`/p/${PROJECT}/lab${path}`, routes)
const PROBE = 'POST /projects/:project/snapshots/:snapshot/lab/probe'
const table = (name: string) => screen.findByRole('region', { name })
const row = (region: HTMLElement, name: string | RegExp) => within(region).getByRole('row', { name })

it('says which pipelines cannot run and why', async () => {
  show()
  expect(await screen.findByRole('heading', { name: '2 of 3 pipelines can run here' })).toBeInTheDocument()
  expect(screen.getByText('BUILDLENS_LAB_DATABASE_URL is not configured')).toBeInTheDocument()
  expect(screen.getByText(/^No model writes them/)).toBeInTheDocument()
})

it.each([
  ['', 'GET /lab/status', 'The state of the lab could not be read.'],
  ['/experiments', 'GET /lab/status', 'The pipelines could not be read.'],
  ['/probe', 'GET /lab/experiments', 'The saved experiments could not be read.'],
  ['/indexes', 'GET /lab/indexes', 'The indexes could not be read.'],
  ['/indexes?index=abc', 'GET /lab/indexes/:index', 'The index could not be read.'],
  ['/runs', 'GET /lab/runs', 'The runs could not be read.'],
  ['/runs?run=bench-1', 'GET /lab/runs/:run/files/:file', 'The record could not be read.'],
  ['/runs?run=bench-1&case=identifier-01.native', 'GET /lab/runs/:run/cases/:case', 'The record of this question could not be read.'],
])('shows a failed read at %s from %s, and tries again', async (path, route, title) => {
  let down = true
  const { server } = show(path, { [route]: () => down ? refuse(503, 'LAB_WORKER_CRASHED') : refuse(404, 'LAB_RUN_NOT_FOUND') })
  const notice = (await screen.findByText(title)).closest<HTMLElement>('[role="alert"]')!
  down = false
  const before = server.calls.length
  fireEvent.click(within(notice).getByRole('button', { name: 'Try again' }))
  await waitFor(() => expect(server.calls.length).toBeGreaterThan(before))
})

it('says that there is no snapshot instead of loading forever', async () => {
  show('/probe', { 'GET /projects/:project/snapshots/latest': refuse(404, 'SNAPSHOT_NOT_FOUND') })
  expect(await screen.findByText('This project has no snapshot yet.')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Compare' })).toBeDisabled()
})

it('says that a missing measure was not measured, and draws nothing for it', async () => {
  show('/runs?run=bench-1')
  const measures = await table('Required evidence delivered, by experiment')
  const missing = row(measures, /^lc-ingest/)
  expect(within(missing).getAllByText('not measured').length).toBeGreaterThan(1)
  expect(missing.querySelector('.lab-bar')).toBeNull()
  expect(missing).not.toHaveTextContent(/\b0\b/)
  expect(row(measures, /^native/).querySelector('.lab-bar')).not.toBeNull()
  expect(row(measures, /^lc-window/)).toHaveTextContent('90 msnot measured')
})

it('sorts measures from the keyboard, says so, and keeps missing values last', async () => {
  show('/runs?run=bench-1')
  const measures = await table('Required evidence delivered, by experiment')
  const header = within(measures).getByRole('columnheader', { name: 'Required evidence delivered' })
  expect(header).toHaveAttribute('aria-sort', 'none')
  const names = () => within(measures).getAllByRole('row').slice(1).map(item => item.firstElementChild?.textContent)
  fireEvent.click(within(header).getByRole('button'))
  expect(header).toHaveAttribute('aria-sort', 'ascending')
  expect(names()).toEqual(['native', 'lc-window', 'lc-ingest'])
  fireEvent.click(within(header).getByRole('button'))
  expect(header).toHaveAttribute('aria-sort', 'descending')
  expect(names()).toEqual(['lc-window', 'native', 'lc-ingest'])
})

it('separates shared questions from all of them, and says what a measure rests on', async () => {
  show('/runs?run=bench-1')
  expect(await screen.findByText('0.2500')).toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('Questions'), { target: { value: 'all' } })
  expect(await screen.findByText('0.5000')).toBeInTheDocument()
  expect(address()).toContain('cases=all')
  expect(screen.getByRole('heading', { name: 'Compared with native' })).toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('Measure'), { target: { value: 'derived:derived_recall@5' } })
  expect(await screen.findByText('Derived, not approved by people.')).toBeInTheDocument()
})

it('does not offer shared questions when the run did not record them', async () => {
  show('/runs?run=bench-1', { 'GET /lab/runs/:run/files/:file': { ...labScores, status: 'authority_changed', summary: { ...labScores.summary, matched: undefined } } })
  expect(await screen.findByLabelText('Questions')).toBeDisabled()
  expect(screen.getByText('0.5000')).toBeInTheDocument()
  expect(screen.getByText('The code changed during the run')).toBeInTheDocument()
})

it('does not show a part that was never timed as taking no time', async () => {
  show('/runs?run=bench-1&case=identifier-01.native')
  expect((await screen.findByText('Stage 8 hybrid')).closest('li')).toHaveTextContent('not timed')
  expect(screen.getByText('ContextService.build total').closest('li')).toHaveTextContent('41.2 ms')
  expect(screen.getByText(/1 of 2 delivered/)).toBeInTheDocument()
})

it('sends only the settings of the contract, and keeps the filters it does not show', async () => {
  const { server } = show('/experiments?experiment=lc-vector', { 'POST /lab/validate': { name: 'lc-vector', pipeline: 'langchain.vector', digest: 'd'.repeat(64) } })
  const depth = await screen.findByLabelText('K')
  expect(depth).toHaveValue('16')
  fireEvent.change(depth, { target: { value: '200' } })
  expect(screen.getByRole('alert')).toHaveTextContent('Enter a whole number from 1 to 100.')
  expect(screen.getByRole('button', { name: 'Check it' })).toBeDisabled()
  fireEvent.change(depth, { target: { value: '8' } })
  fireEvent.click(screen.getByRole('button', { name: 'Check it' }))
  expect(await screen.findByText('The server accepts this configuration.')).toBeInTheDocument()
  const { config } = server.called('POST', /validate$/)[0].body as { config: Record<string, unknown> }
  expect(config).toEqual({ name: 'lc-vector', pipeline: 'langchain.vector', corpus: { mode: 'native_chunks', include_unsupported: false, filters: { locator_prefix: 'app/', language: null, kind: null } }, embedding: { source: 'reuse-stored' }, params: { k: 8, synthesis: false } })
  expect(screen.getByRole('button', { name: 'Save over lc-vector' })).toBeInTheDocument()
})

it('offers only pipelines that can run, and opens the index it built', async () => {
  const { server } = show('/experiments', { 'POST /projects/:project/snapshots/:snapshot/lab/indexes': labManifest })
  expect(await screen.findByRole('option', { name: /Custom LangChain VectorStore.*cannot run here/ })).toBeDisabled()
  fireEvent.change(screen.getByLabelText('Pipeline'), { target: { value: 'langchain.vector' } })
  await waitFor(() => expect(screen.getByRole('button', { name: 'Build its index' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: 'Build its index' }))
  fireEvent.click(await screen.findByRole('link', { name: 'Look inside it' }))
  expect(await screen.findByRole('heading', { name: 'One index' })).toBeInTheDocument()
  expect(server.called('POST', /lab\/indexes$/)[0].path).toContain(snapshot.id)
})

async function ask(question: string) {
  fireEvent.change(await screen.findByLabelText('Question'), { target: { value: question } })
  for (const name of ['native', 'lc-vector']) { const box = await screen.findByLabelText(name); if (!(box as HTMLInputElement).checked) fireEvent.click(box) }
  await waitFor(() => expect(screen.getByRole('button', { name: 'Compare' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: 'Compare' }))
}

it('compares experiments side by side and never shows the answer to an earlier question', async () => {
  let finish: (value: unknown) => void = () => undefined
  let calls = 0
  const { server } = show('/probe', { [PROBE]: () => { calls += 1; return calls === 1 ? new Promise(resolve => { finish = resolve }) : labProbe } })
  await ask('first')
  await waitFor(() => expect(calls).toBe(1))
  await ask('second')
  const agree = await table('Rank in each experiment')
  expect(row(agree, /models\.py/)).toHaveTextContent('app/orders/models.py21')
  expect(row(agree, /service\.py/)).toHaveTextContent('not in it')
  expect(screen.getByText(/1 result could not be found in the snapshot and is not compared/)).toBeInTheDocument()
  const stale: ProbeResponse = { question: 'first', overlap: {}, results: [{ ok: false, pipeline: 'x', error: { code: 'LAB_WORKER_TIMEOUT', message: 'STALE' } }] }
  await act(async () => finish(stale))
  expect(screen.queryByText('STALE')).not.toBeInTheDocument()
  const sent = server.called('POST', /probe$/)[1].body as { question: string; configs: Record<string, unknown>[] }
  expect(sent.question).toBe('second')
  expect(sent.configs.every(config => !('valid' in config) && !('digest' in config))).toBe(true)
})

it('opens the text of a result, and says when it is not in the snapshot', async () => {
  show('/probe')
  await ask('orders')
  fireEvent.click(await screen.findByRole('button', { name: /routes\.py/ }))
  expect(address()).toContain('evidence=1.x9')
  const rail = (await screen.findByRole('heading', { name: 'Result 2 of lc-vector' })).closest<HTMLElement>('.rail-body')!
  expect(rail).toHaveTextContent('BuildLens could not find this text in the snapshot.')
  expect(within(rail).getByRole('region', { name: 'Text of the result' })).toHaveTextContent('def create_order')
})

it('lists every piece of a file, opens one with its real lines, and counts what is lost', async () => {
  show(`/indexes?index=${labManifest.index_id}&file=app%2Forders%2Fservice.py`)
  const pieces = await table('Pieces of the file, in order')
  expect(within(pieces).getAllByRole('row')).toHaveLength(5)
  expect(screen.getByText(/1 framework piece could not be placed/)).toBeInTheDocument()
  expect(screen.getByText('44 sources were left out, so this index cannot find them.')).toBeInTheDocument()
  fireEvent.click(within(pieces).getByRole('button', { name: '27–40' }))
  const rail = (await screen.findByRole('heading', { name: 'Piece by the framework' })).closest<HTMLElement>('.rail-body')!
  expect(rail).toHaveTextContent('line 4')
  expect(within(rail).getByText('return 1', { exact: false })).toBeInTheDocument()
})

it('reports what loaders let through, and claims nothing for a loader that crashed', async () => {
  show('/loaders')
  fireEvent.click(await screen.findByRole('button', { name: 'Make the folder and compare' }))
  const findings = await table('Findings for each loader')
  expect(row(findings, /^LlamaIndex reader/)).toHaveTextContent('notes/token.md')
  const crashed = row(findings, /^LangChain folder loader/)
  expect(within(crashed).getAllByText('not measured')).toHaveLength(5)
  expect(within(crashed).queryByText('No')).not.toBeInTheDocument()
  expect(screen.getByText('Read from outside the folder')).toBeInTheDocument()
})
