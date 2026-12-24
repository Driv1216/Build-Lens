import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { WorkflowPanel } from './WorkflowPanel'
import { PROJECT, session } from '../../test/data'
import { Providers } from '../../test/render'
import { StubServer, paired, type StubRoutes } from '../../test/server'

const spec = { definition: 'investigation', native_run: 'native', revision: 'snapshot', verification: null }
const state = { id: 'w', project: PROJECT, generation: 2, status: 'ready', phase: 'created', pending_ref: '', cursor: 0, version: 'runtime.v2', spec }
const base = '/projects/:project/runtime/workflows'
function open(routes: StubRoutes) {
  const server = new StubServer({ ...paired, ...routes })
  vi.stubGlobal('fetch', server.fetch)
  render(<Providers><WorkflowPanel project={PROJECT} nativeRun="native" revision="snapshot" definition="investigation" operator={session} confirmation="native" /></Providers>)
  return server
}
it('only advances when explicitly asked', async () => {
  let started = false
  const server = open({ ['GET ' + base]: () => started ? [state] : [], ['POST ' + base]: () => { started = true; return state }, ['POST ' + base + '/w/advance']: state })
  await userEvent.click(await screen.findByText('Start a workflow'))
  const advance = await screen.findByText('Run the next step')
  expect(server.called('POST', /workflows/)).toHaveLength(1)
  await userEvent.click(advance)
  expect(server.called('POST', /advance$/)[0].body).toMatchObject({ generation: 2 })
})
it.each([true, false])('binds the displayed decision and resumes by reference, review required %s', async required => {
  const decision = { kind: 'repair_prepare', body: {}, confirmation: 'original', review_required: required, review: '' }
  const review = required ? 'Checked every changed path and the frozen oracle.' : ''
  const server = open({ ['GET ' + base]: [{ ...state, pending_ref: 'pending', status: 'paused' }],
    ['GET ' + base + '/w/preview']: decision, ['POST ' + base + '/w/preview']: { ...decision, review, confirmation: 'updated' },
    ['POST ' + base + '/w/decisions']: { id: 'ref' }, ['POST ' + base + '/w/resume']: state })
  const button = await screen.findByText('Review the decision')
  if (required) {
    fireEvent.change(await screen.findByLabelText(/Impact review/), { target: { value: review } })
    expect(button).toBeDisabled()
    await userEvent.click(screen.getByText('Update the decision'))
  }
  await waitFor(() => expect(button).toBeEnabled())
  await userEvent.click(button)
  await userEvent.click(screen.getByText('Approve and continue'))
  await waitFor(() => expect(server.called('POST', /resume$/)[0].body).toMatchObject({ decision: 'ref', generation: 2 }))
  expect(server.called('POST', /decisions$/)[0].body).toMatchObject({ confirmation: required ? 'updated' : 'original', review })
})
