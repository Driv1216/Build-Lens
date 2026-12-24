import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { expect, it } from 'vitest'
import type { Investigation } from '../../api/investigations'
import { investigation, PLAN, PROJECT, snapshot } from '../../test/data'
import { address, renderApp } from '../../test/render'
import { refuse, type StubRoutes } from '../../test/server'

const RUN = 'GET /projects/:project/investigations/:run'
const running: Investigation = { ...investigation, checkpoint: 0, status: 'running', usage: {}, questions: [], hypotheses: [], evidence: [], limits: [], report: null }
const show = (query = `?run=${investigation.id}`, routes: StubRoutes = {}) => renderApp(`/p/${PROJECT}/investigate${query}`, routes)
const post = (name: string) => `POST /projects/:project/investigations/:run/${name}`

it('says that the investigation could not be opened, and tries again', async () => {
  let down = true
  show(undefined, { [RUN]: () => down ? refuse(503, 'PLAN_DATABASE_UNAVAILABLE') : investigation })
  expect(await screen.findByText('The investigation could not be opened.')).toBeInTheDocument()
  down = false
  fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
  expect(await screen.findByRole('heading', { name: 'Why is the same order stored twice?' })).toBeInTheDocument()
})

it('works by itself and stops at the exact approval without sending', async () => {
  const { server } = show(undefined, {
    [RUN]: running, [post('slice')]: { ...running, checkpoint: 3, status: 'awaiting_approval' },
    'GET /projects/:project/investigations/:run/preview': { digest: 'd'.repeat(64), model: 'fixture', provider: 'local', destination: 'loopback', canonical: '<script>untrusted()</script>', expires_at: 1, checkpoint: 3 },
    [post('skip')]: { ...running, checkpoint: 4, status: 'completed', limits: ['NO_RUNTIME_VERIFICATION'] },
    [post('approve')]: { ...running, checkpoint: 5 },
  })
  expect(await screen.findByRole('heading', { name: 'A request to a model' })).toBeInTheDocument()
  await waitFor(() => expect(screen.getByRole('button', { name: 'Review and approve' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: 'Review and approve' }))
  const sheet = await screen.findByRole('dialog', { name: 'Send this request to a model' })
  expect(sheet).toHaveTextContent('<script>untrusted()</script>')
  expect(document.querySelector('script')).toBeNull()
  fireEvent.click(within(sheet).getByRole('button', { name: 'Cancel' }))
  fireEvent.click(screen.getByRole('button', { name: 'Go on without a model' }))
  expect(await screen.findByText('Nothing was run.')).toBeInTheDocument()
  expect(server.called('POST', /slice$/)).toHaveLength(1)
  expect(server.called('POST', /approve$/)).toHaveLength(0)
})

it('sends exactly the digest that was reviewed', async () => {
  const { server } = show(undefined, {
    [RUN]: { ...running, checkpoint: 3, status: 'awaiting_approval' }, [post('approve')]: { ...investigation, checkpoint: 5 },
    'GET /projects/:project/investigations/:run/preview': { digest: 'd'.repeat(64), model: 'fixture', provider: 'local', destination: 'loopback', canonical: '{}', expires_at: 1, checkpoint: 3 },
  })
  await waitFor(() => expect(screen.getByRole('button', { name: 'Review and approve' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: 'Review and approve' }))
  fireEvent.click(await screen.findByRole('button', { name: 'Send this request once' }))
  await waitFor(() => expect(server.called('POST', /approve$/)[0]?.body).toMatchObject({ digest: 'd'.repeat(64), expected_checkpoint: 3 }))
  expect(await screen.findByText('Finished')).toBeInTheDocument()
})

it('stops the step on the server and starts no other when the page closes', async () => {
  let started = 0
  const { server, unmount } = show(undefined, { [RUN]: running, [post('slice')]: () => { started += 1; return new Promise(() => undefined) } })
  await waitFor(() => expect(started).toBe(1))
  unmount()
  await new Promise(resolve => setTimeout(resolve, 250))
  expect(server.called('POST', /slice$/)).toHaveLength(1)
})

it('waits after a failed step instead of trying again by itself', async () => {
  let fails = true
  const { server } = show(undefined, { [RUN]: running, [post('slice')]: () => fails ? refuse(409, 'INVESTIGATION_PROJECT_BUSY') : { ...investigation, checkpoint: 2 } })
  expect(await screen.findByText('A step failed, so the investigation is waiting.')).toBeInTheDocument()
  await new Promise(resolve => setTimeout(resolve, 300))
  expect(server.called('POST', /slice$/)).toHaveLength(1)
  fails = false
  fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
  expect(await screen.findByText('Finished')).toBeInTheDocument()
})

it('puts what speaks against an explanation beside what supports it', async () => {
  show()
  const support = (await screen.findByRole('heading', { name: 'For it' })).closest('section')!
  const against = screen.getByRole('heading', { name: 'Against it' }).closest('section')!
  expect(support.parentElement).toBe(against.parentElement)
  expect(within(against).getByRole('button', { name: 'E2, exhibit from app/orders/models.py line 12' })).toBeInTheDocument()
  expect(screen.getByText('Two quick requests would both reach the insert.').closest('.model-text')).toHaveTextContent('Model interpretation')
  expect(support.closest('.model-text')).toBeNull()
})

it('opens an exhibit and checks it again', async () => {
  show(undefined, { 'GET /projects/:project/investigations/:run/evidence/:reference': { evidence_verification: 'unverified', evidence_availability: 'captured_and_unreverified', capture_integrity: 'intact', reason: 'EVIDENCE_CHANGED_OR_UNAVAILABLE', dependent_findings: 'qualified' } })
  fireEvent.click((await screen.findAllByRole('button', { name: 'E1, exhibit from app/orders/service.py line 43' }))[0])
  expect(address()).toContain('evidence=found-1')
  const rail = (await screen.findByRole('heading', { name: 'Exhibit 1' })).closest<HTMLElement>('.rail-body')!
  expect(rail.querySelector('li.cited')).toHaveTextContent('self.session.add(row)')
  expect(within(rail).getByText('Not checked since it was found')).toBeInTheDocument()
  fireEvent.click(within(rail).getByRole('button', { name: 'Check it again' }))
  expect(await within(rail).findByText('The result is different now, or can no longer be computed.')).toBeInTheDocument()
  expect(within(rail).getByText('Could not be confirmed')).toBeInTheDocument()
})

it('keeps the state of the report apart from its evidence and its freshness', async () => {
  const { server } = show()
  expect(await screen.findByText('Unchanged since it was written')).toBeInTheDocument()
  expect(screen.getByText('Replaced by a newer one, or not available')).toBeInTheDocument()
  expect(screen.getByText(/^Not checked again\./)).toBeInTheDocument()
  expect(server.called('POST', /slice$/)).toHaveLength(0)
})

it('takes chosen explanations into a plan', async () => {
  const { server } = show(undefined, { [post('handoff')]: { id: PLAN } })
  fireEvent.click(await screen.findByRole('checkbox', { name: /stores a row/ }))
  fireEvent.click(screen.getByRole('button', { name: 'Plan from 1 explanation' }))
  await waitFor(() => expect(address()).toContain(`/plan?plan=${PLAN}`))
  expect(server.called('POST', /handoff$/)[0].body).toMatchObject({ selected_findings: ['h1'], expected_checkpoint: 9 })
})

it('starts from the file in the address, for the snapshot on screen', async () => {
  const { server } = show('?locator=app%2Forders%2Fservice.py', { 'POST /projects/:project/investigations': investigation })
  expect(await screen.findByLabelText('Files, one per line')).toHaveValue('app/orders/service.py')
  fireEvent.change(screen.getByLabelText('What do you see, or want to know?'), { target: { value: 'Why twice?' } })
  fireEvent.click(screen.getByRole('button', { name: 'Investigate' }))
  await waitFor(() => expect(address()).toContain(`run=${investigation.id}`))
  expect(server.called('POST', /investigations$/)[0].body).toMatchObject({ intent: { question: 'Why twice?', snapshot_id: snapshot.id, baseline_id: null, locators: ['app/orders/service.py'], profile: 'local', model_opt_in: false } })
})
