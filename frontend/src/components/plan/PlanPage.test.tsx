import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it } from 'vitest'
import { earlier, plan, PLAN, PROJECT, retained, REVISION, snapshot } from '../../test/data'
import { address, renderApp } from '../../test/render'
import { paired, refuse, type StubRoutes } from '../../test/server'

const at = (query = '') => `/p/${PROJECT}/plan${query}`
const show = (query = '', routes: StubRoutes = {}) => renderApp(at(query), routes)
const draft = (query = '', routes: StubRoutes = {}) => show(`?plan=${PLAN}${query}`, routes)
const published = (query = '', routes: StubRoutes = {}) => show(`?plan=${PLAN}&revision=${REVISION}${query}`, routes)
const PLANS = `/projects/${PROJECT}/plans`

it('keeps the objective and requirements when another snapshot is chosen', async () => {
  const { server } = show('', { 'POST /projects/:project/plans': plan })
  fireEvent.change(await screen.findByLabelText('What should change, and why?'), { target: { value: 'Reject duplicate orders' } })
  fireEvent.click(screen.getByRole('button', { name: 'Add a requirement' }))
  fireEvent.change(screen.getByLabelText('Requirement 1'), { target: { value: 'Old clients keep working' } })
  await userEvent.click(screen.getByRole('button', { name: /^Snapshot #12/ }))
  await userEvent.click(await screen.findByRole('button', { name: /^#11/ }))
  await waitFor(() => expect(address()).toContain(earlier.id))
  expect(screen.getByLabelText('What should change, and why?')).toHaveValue('Reject duplicate orders')
  expect(screen.getByLabelText('Requirement 1')).toHaveValue('Old clients keep working')
  await waitFor(() => expect(screen.getByRole('button', { name: 'Create the plan' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: 'Create the plan' }))
  await waitFor(() => expect(address()).toContain(`plan=${PLAN}`))
  expect(server.called('POST', PLANS)[0].body).toMatchObject({ intent: { snapshot_id: earlier.id, objective: 'Reject duplicate orders', requirements: [{ text: 'Old clients keep working', hard: true, family: 'other' }] } })
})

it('refuses a ninth file instead of dropping it', async () => {
  const { server } = show()
  fireEvent.change(await screen.findByLabelText('What should change, and why?'), { target: { value: 'Reject duplicate orders' } })
  fireEvent.change(screen.getByLabelText('Files, one per line'), { target: { value: Array.from({ length: 9 }, (_, index) => `f${index}.py`).join('\n') } })
  fireEvent.click(screen.getByRole('button', { name: 'Create the plan' }))
  expect(await screen.findByText('Name at most 8 files and 8 functions.')).toBeInTheDocument()
  expect(server.called('POST', PLANS)).toHaveLength(0)
})

it('revises a revision and keeps the identity and weight of what was asked', async () => {
  const intent = { ...retained.revision.intent, constraints: [{ id: 'stable-preference', text: 'Prefer two rollout windows', hard: false, family: 'api' }], baseline: [{ kind: 'contract', target: 'v1', property: 'available', value: true }] }
  const { server } = published('', { 'GET /projects/:project/plans/:plan/revisions/:revision': { ...retained, revision: { ...retained.revision, intent } }, 'POST /projects/:project/plans/:plan/revise': plan })
  fireEvent.click(await screen.findByRole('button', { name: 'Revise this plan' }))
  expect(within(screen.getByRole('group', { name: 'Limits on how it is done' })).getByLabelText('Required')).not.toBeChecked()
  fireEvent.change(screen.getByLabelText('What should change, and why?'), { target: { value: 'Update the rollout' } })
  fireEvent.click(screen.getByRole('button', { name: 'Create the new draft' }))
  await waitFor(() => expect(address()).not.toContain('revision='))
  expect(server.called('POST', /revise$/)[0].body).toMatchObject({ parent: REVISION, intent: { ...intent, objective: 'Update the rollout' } })
})

it('marks model text, and never as evidence', async () => {
  published()
  const label = await screen.findByText('Model interpretation')
  expect(label.closest('.model-text')).toHaveTextContent('Remember a key for each request')
  expect(label.closest('.model-text')).toHaveTextContent('stub-model')
  fireEvent.click(screen.getByRole('tab', { name: 'What to test' }))
  expect(await screen.findByText('No task in the plan checks this yet.')).toBeInTheDocument()
  expect(screen.queryByText('Model interpretation')).not.toBeInTheDocument()
})

it('orders tasks by the checked order, not by the draft', async () => {
  published('&part=tasks')
  const tasks = await screen.findAllByText(/^(Add a unique column|Use the key in the service)$/)
  expect(tasks.map(item => item.textContent)).toEqual(['Add a unique column', 'Use the key in the service'])
  expect(screen.getByText(/After task 1: the column must exist/)).toBeInTheDocument()
})

it('shows problems, open questions and what holds side by side', async () => {
  published('&part=findings')
  expect(await screen.findByRole('heading', { name: 'Problems found (0)' })).toBeInTheDocument()
  const undecided = screen.getByRole('heading', { name: 'Could not be decided (1)' }).closest('section')!
  expect(undecided).toHaveTextContent('What a proposed change affects is not known yet.')
  expect(screen.getByRole('heading', { name: 'Holds (1)' })).toBeInTheDocument()
})

it('opens one exhibit with the stored source, the limits and its number in the address', async () => {
  published()
  fireEvent.click((await screen.findAllByRole('button', { name: 'E1, exhibit from app/orders/service.py line 41' }))[0])
  expect(address()).toContain('evidence=ev-1')
  const rail = (await screen.findByRole('heading', { name: 'Exhibit 1' })).closest<HTMLElement>('.rail-body')!
  expect(await within(rail).findByText('Only words were searched, not meaning.')).toBeInTheDocument()
  await waitFor(() => expect(rail).toHaveTextContent('self.session.add(row)'))
  expect(within(rail).getByText('Current for this snapshot')).toBeInTheDocument()
})

it('withholds stored text that does not match the evidence', async () => {
  published('&evidence=ev-1', { 'GET /projects/:project/snapshots/:snapshot/processing/chunks/:chunk': { id: 'chunk-1', locator: 'x', run_id: 'r', content_hash: '0'.repeat(64), span: { start_line: 1, end_line: 1 }, content: 'other text' } })
  expect(await screen.findByText('The stored text does not match this evidence, so it is withheld.')).toBeInTheDocument()
  expect(screen.queryByText('other text')).not.toBeInTheDocument()
})

it('does not call old evidence current', async () => {
  published('&evidence=ev-2', { 'GET /projects/:project/plans/:plan/revisions/:revision': { ...retained, freshness: 'stale', changed_authority: ['catalog', 'flow'] } })
  expect(await screen.findByText('Rebuilt since: catalog, flow model.')).toBeInTheDocument()
  expect(await screen.findByText('Rebuilt since this revision')).toBeInTheDocument()
  expect(screen.queryByText('Current for this snapshot')).not.toBeInTheDocument()
})

it('shows the exact request and sends it only after approval', async () => {
  const { server } = draft('', {
    'GET /projects/:project/plans/:plan': { ...plan, provider_activity: [] },
    'POST /projects/:project/plans/:plan/preview': { digest: '8'.repeat(64), provider: 'gemini', model: 'stub-model', destination: 'gemini', canonical: '{"prompt":"plan this"}' },
    'POST /projects/:project/plans/:plan/generate': plan,
  })
  fireEvent.click(await screen.findByRole('button', { name: 'Ask the model again' }))
  const sheet = await screen.findByRole('dialog', { name: 'Send this request to a model' })
  expect(sheet).toHaveTextContent('{"prompt":"plan this"}')
  expect(server.called('POST', /generate$/)).toHaveLength(0)
  fireEvent.click(within(sheet).getByRole('button', { name: 'Send this request' }))
  await waitFor(() => expect(server.called('POST', /generate$/)[0]?.body).toEqual({ digest: '8'.repeat(64) }))
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
})

it('confirms an assumed change by its digest', async () => {
  const { server } = draft('', { 'POST /projects/:project/plans/:plan/candidates/:candidate/confirm': plan })
  expect(await screen.findByText('Require a parameter: create_order.key')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('checkbox', { name: 'Prepare the file first if needed' }))
  fireEvent.click(screen.getByRole('button', { name: 'Analyse this change' }))
  await waitFor(() => expect(server.called('POST', /cand-1\/confirm$/)[0]?.body).toEqual({ digest: 'e'.repeat(64), prepare: true }))
})

it('publishes the draft and opens the exact revision', async () => {
  draft('', { 'POST /projects/:project/plans/:plan/publish': retained })
  fireEvent.click(await screen.findByRole('button', { name: 'Publish this revision' }))
  await waitFor(() => expect(address()).toContain(`revision=${REVISION}`))
})

it('keeps a pasted draft that is not valid', async () => {
  const { server } = draft()
  fireEvent.change(await screen.findByLabelText('Draft as JSON'), { target: { value: '{' } })
  fireEvent.click(screen.getByRole('button', { name: 'Check and use this draft' }))
  expect(await screen.findByText('This is not valid JSON.')).toBeInTheDocument()
  expect(screen.getByLabelText('Draft as JSON')).toHaveValue('{')
  expect(server.called('POST', /draft$/)).toHaveLength(0)
})

it('asks for pairing when a revision includes an image', async () => {
  published('', { 'GET /projects/:project/plans/:plan/revisions/:revision': { id: REVISION, digest: 'f'.repeat(64), access: 'operator_required' } })
  expect(await screen.findByText('This revision includes an image.')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Pair this browser' })).toBeInTheDocument()
})

it('leads from an approved strategy to a Build on the same page', async () => {
  published('', { ...paired, 'POST /projects/:project/plans/:plan/revisions/:revision/review': { strategy: 'idempotency-key', review: 'a'.repeat(64), generation: 1, current: 'approval-1', binding_current: true, recorded_exceptions: {}, blockers: {}, warnings: [], invalid: [], coverage: 'the encoded scope' } })
  expect(await screen.findByRole('heading', { name: 'Build from this revision' })).toBeInTheDocument()
  expect(await screen.findByRole('button', { name: 'Prepare a Build' })).toBeInTheDocument()
  expect(screen.getByLabelText('Files, one per line')).toHaveValue('app/orders/service.py')
})

it('marks a plan made for another snapshot and offers that one', async () => {
  draft(`&snapshot=${earlier.id}`)
  fireEvent.click(await screen.findByRole('button', { name: 'Show that snapshot' }))
  await waitFor(() => expect(address()).toContain(snapshot.id))
})

it('says that a plan could not be read', async () => {
  draft('', { 'GET /projects/:project/plans/:plan': refuse(404, 'PLAN_NOT_FOUND') })
  expect(await screen.findByText('The plan could not be read.')).toBeInTheDocument()
})
