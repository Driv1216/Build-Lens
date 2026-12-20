import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { expect, test, vi } from 'vitest'
import { buildRequest, type BuildRun } from '../../api/build'
import { BuildCompletion } from './BuildCompletion'

vi.mock('../../api/build', () => ({ buildRequest: vi.fn() }))

test('verification does not apply files until exact preview and explicit quiescence acceptance', async () => {
  const state = { status: 'ready_for_verification', grant: { run: 'run' } } as BuildRun
  const session = { project: 'project', csrf: 'csrf', expires_in_seconds: 3600 }
  const verified = { state: { id: 'evidence', generation: 4, status: 'complete', report: { status: 'verified' } }, confirmation: 'spec' }
  vi.mocked(buildRequest).mockResolvedValueOnce(verified)
    .mockResolvedValueOnce({ confirmation: 'exact-application', proposal: {
      rows: [{ path: 'main.py', effect: 'replace' }], assumption: 'Pause external writers.',
    } }).mockResolvedValueOnce({ generation: 7 })
    .mockResolvedValueOnce({ status: 'applied_under_quiescence', retained_versions: '/private/retained' })
  render(<BuildCompletion state={state} session={session} />)
  fireEvent.change(screen.getByLabelText('Verification session'), { target: { value: 'evidence' } })
  fireEvent.click(screen.getByRole('button', { name: 'Open verification' }))
  fireEvent.click(await screen.findByRole('button', { name: 'Preview checkout application' }))
  const apply = await screen.findByRole('button', { name: 'Accept and apply displayed changes' })
  expect(apply).toBeDisabled()
  expect(vi.mocked(buildRequest).mock.calls.some(call => call[2] === 'application')).toBe(false)
  fireEvent.click(screen.getByRole('checkbox', { name: /reviewed this result and paused/ }))
  fireEvent.click(apply)
  await waitFor(() => expect(buildRequest).toHaveBeenCalledWith('project', 'run', 'application', 'csrf', {
    generation: 7, request: expect.any(String), confirmation: 'exact-application',
    verification: 'evidence', quiescent: true,
  }))
  expect(await screen.findByText('Application: applied under quiescence')).toBeInTheDocument()
})
