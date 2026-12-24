import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it } from 'vitest'
import { archDetail, archEdges, archFindings, architectureStatus, archRules, entity, PROJECT } from '../../test/data'
import { address, renderApp } from '../../test/render'
import { refuse, type StubRoutes } from '../../test/server'

const base = '/projects/:project/snapshots/:snapshot/architecture'
const show = (query = '', routes: StubRoutes = {}) => renderApp(`/p/${PROJECT}/architecture${query}`, routes)
const NODE = '?node=module%3Aapp%2Forders%2Fservice.py'
const rail = async (number: number) => (await screen.findByRole('heading', { name: `Exhibit ${number}` })).closest<HTMLElement>('.rail-body')!

it('says which languages were not read, and why imports are unresolved', async () => {
  show()
  expect(await screen.findByRole('complementary', { name: 'Coverage gaps' })).toHaveTextContent('Go 2, SQL 1')
  const reasons = await screen.findByRole('region', { name: 'Unresolved imports' })
  expect(reasons).toHaveTextContent('No file in this snapshot matches the import. 3 statements')
  expect(reasons).toHaveTextContent('@/ (3)')
  expect(screen.queryByText(/tsconfig is never read/)).not.toBeInTheDocument()
})

it('keeps an unresolved import visible with its reason and opens it as an exhibit', async () => {
  show(NODE)
  expect(await screen.findByText('shared.money')).toBeInTheDocument()
  expect(screen.getByText('Not found')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: /^E2,/ }))
  const open = await rail(2)
  expect(within(open).getByText('Unknown')).toBeInTheDocument()
  expect(open).toHaveTextContent('No file in this snapshot matches the import.')
  expect(address()).toContain('evidence=edge')
})

it('shows the import line behind a relation from its catalog fact', async () => {
  const fact = { ...entity.facts[0], fact_digest: 'f'.repeat(64), rendered_text: 'imports Order at line 43', fact_kind: 'relation' as const }
  const edge = { ...archEdges.models, evidence: [{ source: 'catalog' as const, digest: 'f'.repeat(64) }] }
  show(NODE, { [`GET ${base}/node`]: { ...archDetail, outgoing: [edge] }, 'GET /projects/:project/snapshots/:snapshot/semantic/entities/:entity': { ...entity, facts: [fact] } })
  fireEvent.click(await screen.findByRole('button', { name: /^E1,/ }))
  const open = await rail(1)
  await waitFor(() => expect(open.querySelector('li.cited')).toHaveTextContent('43'))
})

it('does not claim that nothing is used when the file was not read', async () => {
  show(NODE, { [`GET ${base}/node`]: { ...archDetail, node: { ...archDetail.node, coverage_state: 'not_analysed' }, outgoing: [], outgoing_total: 0 } })
  expect(await screen.findByText('Not known, because the file was not fully read.')).toBeInTheDocument()
  expect(screen.getByText('This file was not analysed, so its imports are unknown.')).toBeInTheDocument()
})

it('states a rule that cannot be determined with the gap that causes it', async () => {
  show('?view=rules')
  expect(await screen.findByText('Broken')).toBeInTheDocument()
  expect(screen.getByText('Cannot be determined')).toBeInTheDocument()
  expect(screen.getByText('Some files on this side list declarations only, so their imports are unknown.')).toBeInTheDocument()
  expect(screen.getByText('FILE_SYNTAX_ONLY').closest('details')).not.toHaveAttribute('open')
})

it('saves rules only when they are valid, and keeps the text when the server refuses', async () => {
  const { server } = show('?view=rules', { [`GET ${base}/rule-results`]: refuse(404, 'ARCHITECTURE_RULES_NOT_FOUND'), 'POST /projects/:project/architecture-rules': refuse(422, 'ARCHITECTURE_RULES_INVALID', { message: "Each rule needs a unique, plain 'name'." }) })
  const text = await screen.findByRole('textbox', { name: 'Rules' })
  fireEvent.change(text, { target: { value: '{' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save as a new version' }))
  expect(await screen.findByText('This is not valid JSON.')).toBeInTheDocument()
  expect(server.called('POST', /architecture-rules$/)).toHaveLength(0)
  fireEvent.change(text, { target: { value: '[{}]' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save as a new version' }))
  expect(await screen.findByText("Each rule needs a unique, plain 'name'.")).toBeInTheDocument()
  expect(text).toHaveValue('[{}]')
})

it('says there may be more when a search met something unread', async () => {
  show(`${NODE}&tab=reach`)
  const limits = await screen.findByRole('complementary', { name: 'Limits of this search' })
  expect(limits).toHaveTextContent('There may be more.')
  expect(limits).toHaveTextContent('1 import not resolved')
  expect(limits).toHaveTextContent('1 file not fully read')
})

it('lists the files of the map for the keyboard', async () => {
  show(`${NODE}&tab=map`)
  const list = await screen.findByRole('list', { name: 'Files on the map' })
  const target = within(list).getByRole('button', { name: 'app/orders/models.py' })
  target.focus()
  await userEvent.keyboard('{Enter}')
  expect(address()).toContain('node=module%3Aapp%2Forders%2Fmodels.py')
})

it('reads findings of the chosen kind from the server, not from the first page', async () => {
  const { server } = show('?view=diagnostics', { [`GET ${base}/diagnostics`]: archFindings })
  await screen.findByText('An import matches no file', { selector: 'p' })
  fireEvent.change(screen.getByLabelText('Kind'), { target: { value: 'IMPORT_CYCLE' } })
  await waitFor(() => expect(server.called('GET', /diagnostics$/).at(-1)?.query.get('code')).toBe('IMPORT_CYCLE'))
})

it('presents API matches as candidates with their assumptions', async () => {
  show('?view=api')
  expect(await screen.findByText(/not that it is ever sent/)).toBeInTheDocument()
  expect(screen.getByText('Fits one endpoint')).toBeInTheDocument()
  expect(screen.getByText(/fallback written in the code/)).toBeInTheDocument()
  expect(screen.getByText('Unknown clients').nextSibling).toHaveTextContent('not measured')
})

it('says that a missing migration cannot be determined when files are unread', async () => {
  show('?view=database')
  expect(await screen.findByText('Cannot be determined: no migration creates this table')).toBeInTheDocument()
})

it('never shows one part’s relations under another', async () => {
  let release: (value: unknown) => void = () => undefined
  show(NODE, { [`GET ${base}/node`]: ({ query }: { query: URLSearchParams }) => query.get('key') === 'module:app/orders/service.py' ? archDetail : new Promise(resolve => { release = resolve }) })
  await screen.findByText('shared.money')
  fireEvent.click(screen.getByRole('button', { name: 'app/orders/models.py' }))
  await waitFor(() => expect(screen.getByText('Loading this part…')).toBeInTheDocument())
  expect(screen.queryByText('shared.money')).not.toBeInTheDocument()
  release({ ...archDetail, outgoing: [] })
  await screen.findByText('Nothing recorded.')
})

it('shows nothing from an unverified or outdated model', async () => {
  const failed = show('?view=cycles', { [`GET ${base}/cycles`]: refuse(409, 'ARCHITECTURE_INTEGRITY_FAILED', { message: 'Architecture verification failed.' }) })
  expect(await screen.findByText('Architecture verification failed.')).toBeInTheDocument()
  failed.unmount()
  show('', { [`GET ${base}`]: { ...architectureStatus, freshness: 'stale', freshness_reasons: ['CATALOG_AUTHORITY_CHANGED'] }, [`GET ${base}/rule-results`]: archRules })
  expect(await screen.findByText('The architecture model is out of date.')).toBeInTheDocument()
  expect(screen.queryByRole('tablist')).not.toBeInTheDocument()
})
