import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it } from 'vitest'
import { earlier, impactReport, PROJECT, snapshot } from '../../test/data'
import { address, renderApp } from '../../test/render'
import { refuse, type StubRoutes } from '../../test/server'

const at = (query = '') => `/p/${PROJECT}/impact${query}`
const show = (query = '', routes: StubRoutes = {}) => renderApp(at(query), routes)
const RUN = '/projects/' + PROJECT + '/impact/analyses'
const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } })

it('keeps what was typed when another snapshot is chosen', async () => {
  const { server } = show('?from=change')
  fireEvent.change(await screen.findByLabelText('File'), { target: { value: 'app/orders/service.py' } })
  type('Function', 'create_order')
  type('Parameter', 'notify')
  await userEvent.click(screen.getByRole('button', { name: /^Snapshot #12/ }))
  await userEvent.click(await screen.findByRole('button', { name: /^#11/ }))
  await waitFor(() => expect(address()).toContain(earlier.id))
  expect(screen.getByLabelText('File')).toHaveValue('app/orders/service.py')
  expect(screen.getByLabelText('Function')).toHaveValue('create_order')
  fireEvent.click(screen.getByRole('button', { name: 'Analyse this change' }))
  await waitFor(() => expect(server.called('POST', RUN)).toHaveLength(1))
  expect(server.called('POST', RUN)[0].body).toMatchObject({ before: { snapshot_id: earlier.id }, locators: ['app/orders/service.py'] })
})

it('keeps a patch when another tab is opened', async () => {
  show('?from=patch')
  fireEvent.change(await screen.findByLabelText('Unified diff'), { target: { value: '--- a/x' } })
  fireEvent.click(screen.getByRole('tab', { name: 'One change' }))
  fireEvent.click(screen.getByRole('tab', { name: 'A patch' }))
  expect(screen.getByLabelText('Unified diff')).toHaveValue('--- a/x')
})

it('analyses the entity in the address and says what the result does not prove', async () => {
  const { server } = show('?entity=symbol%3Aorders-create')
  expect(await screen.findByText('Some evidence is missing')).toBeInTheDocument()
  expect(server.called('POST', RUN)[0].body).toEqual({ mode: 'entity', before: { snapshot_id: snapshot.id }, entity: 'symbol:orders-create', save: false })
  expect(screen.getByText(/That is not proof that they break/)).toBeInTheDocument()
  expect(screen.getByText('Files in some languages are not analysed for impact, so nothing is known about them.')).toBeInTheDocument()
  expect(screen.getByRole('heading', { name: 'Look at these first' })).toBeInTheDocument()
})

it('never reads an empty result as proof of absence', async () => {
  show('?entity=x', { 'POST /projects/:project/impact/analyses': { ...impactReport, status: 'complete_for_scope', gaps: [], changes: [], findings: [], tests: [], verification_gaps: [], frontier: [] } })
  expect(await screen.findByText(/No affected place was found in what was analysed\. That is not proof that there is none/)).toBeInTheDocument()
})

it('opens a finding as an exhibit with its path, limits and place', async () => {
  show('?entity=x')
  fireEvent.click(await screen.findByRole('button', { name: 'E2, exhibit from web/src/OrderPage.tsx line 64' }))
  expect(address()).toContain('evidence=F2')
  const rail = (await screen.findByRole('heading', { name: 'Exhibit 2' })).closest<HTMLElement>('.rail-body')!
  expect(within(rail).getByText('Inferred', { selector: '.exhibit-tier *' })).toBeInTheDocument()
  expect(within(rail).getByText('Reads the changed field from another file.')).toBeInTheDocument()
  expect(within(rail).getByText('How the clients use the field was not checked.')).toBeInTheDocument()
  expect(within(rail).getByText('How it is connected')).toBeInTheDocument()
})

it('sends one API field change with its part of the contract', async () => {
  const { server } = show('?from=change')
  fireEvent.change(await screen.findByLabelText('Kind of change'), { target: { value: 'remove_api_field' } })
  type('File', 'api.py'); type('Endpoint function', 'items'); type('Field', 'ready')
  fireEvent.click(screen.getByRole('button', { name: 'Analyse this change' }))
  await screen.findByText('Some evidence is missing')
  expect(server.called('POST', RUN)[0].body).toEqual({ mode: 'hypothesis', before: { snapshot_id: snapshot.id }, locators: ['api.py'],
    operations: [{ kind: 'remove_api_field', target: 'items', member: 'ready', family: 'response', value: null }], confirm: true, save: false })
})

it('prepares the file and runs the same change again', async () => {
  let ready = false
  const { server } = show('?from=change', {
    'POST /projects/:project/impact/analyses': () => ready ? impactReport : refuse(409, 'IMPACT_PREPARATION_REQUIRED'),
    'POST /projects/:project/impact/preparations': () => { ready = true; return { status: 'complete', completed: [{ locator: 'api.py', id: 'p', reused: false }], gaps: [], seal: null } },
  })
  fireEvent.change(await screen.findByLabelText('File'), { target: { value: 'api.py' } })
  type('Function', 'items'); type('Parameter', 'ready')
  fireEvent.click(screen.getByRole('button', { name: 'Analyse this change' }))
  fireEvent.click(await screen.findByRole('button', { name: 'Prepare and analyse again' }))
  expect(await screen.findByText('Some evidence is missing')).toBeInTheDocument()
  expect(server.called('POST', /preparations$/)[0].body).toEqual({ selection: { snapshot_id: snapshot.id }, locators: ['api.py'], seal_flow: false })
})

it('shows how a sentence was read before it is used', async () => {
  const { server } = show('?from=sentence', { 'POST /projects/:project/impact/proposals/interpret': {
    candidate: { kind: 'require_parameter', target: 'create_order', member: 'notify', value: null }, unknowns: [],
    targets: [{ key: 'a', locator: 'app/orders/service.py', line: 41 }, { key: 'b', locator: 'app/orders/routes.py', line: 20 }] } })
  fireEvent.change(await screen.findByLabelText('Describe one change'), { target: { value: 'Require parameter notify in create_order' } })
  fireEvent.click(screen.getByRole('button', { name: 'Read it' }))
  expect(await screen.findByText('Require a parameter: create_order.notify')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Yes, analyse this change' })).toBeDisabled()
  expect(server.called('POST', RUN)).toHaveLength(0)
  fireEvent.click(screen.getByRole('radio', { name: /service\.py/ }))
  fireEvent.click(screen.getByRole('button', { name: 'Yes, analyse this change' }))
  await waitFor(() => expect(server.called('POST', RUN)[0]?.body).toMatchObject({ mode: 'hypothesis', locators: ['app/orders/service.py'], confirm: true }))
})

it('compares from the earlier snapshot to the later one with one rule version', async () => {
  const { server } = show('?from=snapshots')
  fireEvent.change(await screen.findByLabelText('Compare snapshot #12 with'), { target: { value: earlier.id } })
  fireEvent.click(screen.getByText('Compare an architecture rule set too'))
  type('Architecture rule version', '3')
  expect(screen.getByRole('button', { name: 'Compare' })).toBeDisabled()
  type('Only these files', 'app/api.py\napp/api.py')
  fireEvent.click(screen.getByRole('button', { name: 'Compare' }))
  await waitFor(() => expect(server.called('POST', RUN)[0]?.body).toEqual({ mode: 'snapshots', before: { snapshot_id: earlier.id }, after: { snapshot_id: snapshot.id },
    locators: ['app/api.py'], architecture_rule_version: 3, save: false }))
})

it('keeps a report at its own address and checks it again', async () => {
  show('?entity=x')
  fireEvent.click(await screen.findByRole('button', { name: 'Keep this report' }))
  await waitFor(() => expect(address()).toContain(`report=${impactReport.result_digest}`))
  fireEvent.click(await screen.findByRole('button', { name: 'Check the evidence again' }))
  expect(await screen.findByText('Unchanged since it was kept')).toBeInTheDocument()
  expect(screen.getByText('Replaced by a newer one')).toBeInTheDocument()
  expect(screen.getByText('Changed since')).toBeInTheDocument()
  expect(screen.getByText('Every item was checked')).toBeInTheDocument()
})

it('marks a kept report that belongs to another snapshot', async () => {
  show(`?report=${impactReport.result_digest}&snapshot=${earlier.id}&evidence=F1`)
  expect(await screen.findByText('This result belongs to another snapshot.')).toBeInTheDocument()
  expect(screen.getByText('Belongs to another snapshot')).toBeInTheDocument()
  expect(screen.queryByText('Current for this snapshot')).not.toBeInTheDocument()
})
