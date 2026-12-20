import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { WorkflowPanel } from './WorkflowPanel'
import { runtimeRequest, type Workflow } from '../../api/runtime'

vi.mock('../../api/runtime', () => ({ runtimeRequest: vi.fn() }))
const session = { project: 'project', csrf: 'csrf', expires_in_seconds: 3600 }
let state: Workflow
beforeEach(() => {
  state = { id: 'workflow', project: 'project', generation: 0, status: 'ready', phase: 'created',
    pending_ref: '', cursor: 0, version: 'runtime.v1', spec: {
      definition: 'investigation', native_run: 'native', revision: 'snapshot', verification: null,
    } }
  vi.mocked(runtimeRequest).mockReset()
  vi.mocked(runtimeRequest).mockImplementation(async (_project, path, _csrf, body) => {
    if (path === '' && !body) return []
    if (path === '' && body) return state
    if (path?.endsWith('/events?after=0')) return []
    if (path?.endsWith('/advance')) { state = { ...state, status: 'complete', generation: 1 }; return state }
    return state
  })
})

it('opens and refreshes retained progress without starting an episode', async () => {
  render(<WorkflowPanel project="project" nativeRun="native" revision="snapshot"
    definition="investigation" operator={session} />)
  fireEvent.click(await screen.findByRole('button', { name: 'Create production workflow' }))
  await screen.findByRole('button', { name: 'Advance workflow' })
  expect(vi.mocked(runtimeRequest).mock.calls.filter(call => call[3])).toHaveLength(1)
  fireEvent.click(screen.getByRole('button', { name: 'Refresh retained progress' }))
  await waitFor(() => expect(runtimeRequest).toHaveBeenCalledWith('project', '/workflow'))
  expect(vi.mocked(runtimeRequest).mock.calls.filter(call => call[3])).toHaveLength(1)
  fireEvent.click(screen.getByRole('button', { name: 'Advance workflow' }))
  await screen.findByText(/complete · created/)
  expect(vi.mocked(runtimeRequest).mock.calls.filter(call => call[1]?.endsWith('/advance'))).toHaveLength(1)
})

it('resumes with the decision reference for the displayed native approval', async () => {
  state = { ...state, status: 'paused', phase: 'approval_required', pending_ref: 'native-preview', generation: 2 }
  vi.mocked(runtimeRequest).mockImplementation(async (_project, path, _csrf, body) => {
    if (path === '' && !body) return [state]
    if (path?.endsWith('/events?after=0')) return []
    if (path?.endsWith('/decisions')) return { id: 'approved-decision' }
    return state
  })
  render(<WorkflowPanel project="project" nativeRun="native" revision="snapshot"
    definition="investigation" operator={session} confirmation={'a'.repeat(64)} />)
  fireEvent.click(await screen.findByRole('button', { name: /Open workflow/ }))
  fireEvent.click(await screen.findByRole('button', { name: /Approve displayed native decision/ }))
  await waitFor(() => expect(vi.mocked(runtimeRequest).mock.calls.some(call =>
    call[1] === '/workflow/resume' && call[3]?.decision === 'approved-decision' && call[3]?.generation === 2)).toBe(true))
})

it('binds a fresh material impact review before approving a repaired comparison', async () => {
  state = { ...state, version: 'runtime.v2', status: 'paused', phase: 'approval_required',
    pending_ref: 'new-candidate:repair_prepare', generation: 5 }
  const reviewed = 'Reviewed the exact changed paths, frozen oracle, and adjacent regression case.'
  vi.mocked(runtimeRequest).mockImplementation(async (_project, path, _csrf, body) => {
    if (path === '' && !body) return [state]
    if (path?.endsWith('/events?after=0')) return []
    if (path?.endsWith('/preview')) return { kind: 'repair_prepare', body: { checkpoint: 'candidate', checks: ['frozen'] },
      confirmation: body ? 'reviewed-digest' : 'empty-review-digest', review_required: true, review: body?.review ?? '' }
    if (path?.endsWith('/decisions')) return { id: 'reviewed-decision' }
    return state
  })
  render(<WorkflowPanel project="project" nativeRun="native" revision="snapshot"
    definition="verification_repair" verification="verification" operator={session} />)
  // Use this verification's exact retained workflow.
  state.spec = { ...state.spec, verification: 'verification' }
  fireEvent.click(await screen.findByRole('button', { name: /Open workflow/ }))
  const approve = await screen.findByRole('button', { name: /Approve displayed native decision/ })
  expect(approve).toBeDisabled()
  fireEvent.change(await screen.findByLabelText(/Material impact review/), { target: { value: reviewed } })
  expect(approve).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: 'Review repaired comparison' }))
  await waitFor(() => expect(approve).toBeEnabled())
  fireEvent.click(approve)
  await waitFor(() => expect(vi.mocked(runtimeRequest).mock.calls.some(call =>
    call[1] === '/workflow/decisions' && call[3]?.confirmation === 'reviewed-digest' && call[3]?.review === reviewed)).toBe(true))
})
