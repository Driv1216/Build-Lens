import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, test, vi } from 'vitest'
import { ApiError } from '../../api/client'
import * as api from '../../api/build'
import { Providers } from '../../test/render'
import { BuildPage } from './BuildPage'

vi.mock('../../api/build', () => ({
  currentSession: vi.fn(), activateSession: vi.fn(), revokeSession: vi.fn(),
  getRun: vi.fn(), getObligations: vi.fn(), transition: vi.fn(),
  buildRequest: vi.fn(),
}))

beforeEach(() => vi.resetAllMocks())

test('disabled controls do not offer browser pairing', async () => {
  vi.mocked(api.currentSession).mockRejectedValue(new ApiError(503, 'BUILD_DISABLED', 'Build disabled'))
  render(<Providers><BuildPage /></Providers>)
  expect(await screen.findByRole('heading', { name: 'Turned off on this server' })).toBeInTheDocument()
  expect(screen.getByText('BUILDLENS_BUILD_ENABLED=true')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Pair browser' })).not.toBeInTheDocument()
})

test('paired approval binds the displayed grant, generation and CSRF token', async () => {
  const project = '00000000-0000-0000-0000-000000000001'
  const run = '00000000-0000-0000-0000-000000000002'
  const checkpoint = 'a'.repeat(64)
  vi.mocked(api.currentSession).mockRejectedValue(new ApiError(401, 'BUILD_OPERATOR_REQUIRED', 'Pair'))
  vi.mocked(api.activateSession).mockResolvedValue({ project, csrf: 'session-csrf', expires_in_seconds: 3600 })
  vi.mocked(api.getRun).mockResolvedValue({
    digest: 'b'.repeat(64), grantDigest: 'c'.repeat(64),
    state: {
      generation: 0, status: 'approval_required', checkpoint, checkpoints: [checkpoint],
      active_task: null, pending_request: null, tasks: [{ id: 'source', prerequisites: [], status: 'pending', checkpoint: null }],
      used: {}, agent: null,
      grant: {
        project, run, plan: 'plan', revision: 'revision', revision_digest: 'd'.repeat(64),
        strategy: 'chosen', baseline: checkpoint,
        scope: { paths: ['main.py'], directories: [], protected: [], effects: ['replace'] },
        budget: {
          profile: 'small', work: { edit_batches: 6, repair_attempts_per_failure: 2 },
          vm: { vcpus: 2, memory_mib: 2048, writable_disk_mib: 8192 },
        },
      },
    },
  })
  vi.mocked(api.getObligations).mockResolvedValue({ generation: 0, checkpoint, obligations: [] })
  vi.mocked(api.transition).mockResolvedValue()
  render(<Providers path={'/build?run=' + run}><BuildPage /></Providers>)
  const code = await screen.findByLabelText('Pairing code')
  fireEvent.change(code, { target: { value: 'pairing-code' } })
  fireEvent.click(screen.getByRole('button', { name: 'Pair browser' }))
  const approve = await screen.findByRole('button', { name: 'Approve displayed write grant' })
  expect(screen.getByText('main.py')).toBeInTheDocument()
  fireEvent.click(approve)
  await waitFor(() => expect(api.transition).toHaveBeenCalledWith(
    project, run, 'approve', 0, 'session-csrf', { confirmation: 'c'.repeat(64) },
  ))
  expect(screen.queryByDisplayValue('pairing-code')).not.toBeInTheDocument()
})
