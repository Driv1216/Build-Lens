import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { beforeEach, expect, it, vi } from 'vitest'
import { request } from '../../api/client'
import { InvestigatePage } from './InvestigatePage'

vi.mock('../../api/client', () => ({ request: vi.fn() }))
const initial = {
  id: 'run', checkpoint: 0, status: 'running',
  intent: { question: 'Why does handler fail?', snapshot_id: 'snapshot' },
  effective_profile: { name: 'local', native_attempts: 12, model_attempts: 0, active_ms: 75000 },
  usage: {}, questions: [], hypotheses: [], evidence: [], limits: [], report: null,
}
beforeEach(() => { vi.mocked(request).mockReset() })

it('advances automatically and stops at the exact approval without sending', async () => {
  vi.mocked(request).mockImplementation(async path => {
    if (path === '/projects') return [{ id: 'project', name: 'Repository' }]
    if (path.endsWith('/investigations')) return []
    if (path.endsWith('/slice')) return { ...initial, checkpoint: 3, status: 'awaiting_approval' }
    if (path.endsWith('/preview')) return { digest: 'exact', model: 'fixture', provider: 'local', destination: 'loopback', canonical: '<script>untrusted()</script>' }
    if (path.endsWith('/skip')) return { ...initial, checkpoint: 4, status: 'completed', limits: ['Approval skipped'] }
    if (path.endsWith('/run')) return initial
    throw new Error(`Unexpected request ${path}`)
  })
  render(<MemoryRouter initialEntries={['/investigate?project=project&run=run']}><InvestigatePage /></MemoryRouter>)
  expect(await screen.findByRole('heading', { name: 'Approve this exact model request' })).toBeInTheDocument()
  await screen.findByText('local · fixture · loopback')
  expect(vi.mocked(request).mock.calls.filter(([path]) => path.endsWith('/slice'))).toHaveLength(1)
  expect(vi.mocked(request).mock.calls.some(([path]) => path.endsWith('/approve'))).toBe(false)
  expect(document.querySelector('script')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Skip and continue locally' }))
  await waitFor(() => expect(screen.getByText('Approval skipped')).toBeInTheDocument())
})

it('stops requesting slices when the workspace closes', async () => {
  let signal: AbortSignal | undefined
  vi.mocked(request).mockImplementation(async (path, options) => {
    if (path === '/projects') return [{ id: 'project', name: 'Repository' }]
    if (path.endsWith('/investigations')) return []
    if (path.endsWith('/slice')) { signal = options?.signal as AbortSignal; return new Promise(() => {}) }
    return initial
  })
  const view = render(<MemoryRouter initialEntries={['/investigate?project=project&run=run']}><InvestigatePage /></MemoryRouter>)
  await waitFor(() => expect(signal).toBeDefined())
  view.unmount()
  expect(signal?.aborted).toBe(true)
  expect(vi.mocked(request).mock.calls.filter(([path]) => path.endsWith('/slice'))).toHaveLength(1)
})

it('keeps terminal report integrity separate from evidence verification and freshness', async () => {
  vi.mocked(request).mockImplementation(async path => {
    if (path === '/projects') return [{ id: 'project', name: 'Repository' }]
    if (path.endsWith('/investigations')) return []
    if (path.endsWith('/report')) return {
      integrity: 'verified_digest', evidence_availability: 'capture_available',
      evidence_verification: 'captured_unverified', freshness: 'authority_changed',
      contract_compatibility: 'replay_required',
    }
    if (path.endsWith('/run')) return {
      ...initial, status: 'completed',
      report: { integrity_digest: 'sealed-report', stop_reason: 'coverage_boundary', next_check: 'Verify deployed behavior', surviving_alternatives: [] },
    }
    throw new Error(`Unexpected request ${path}`)
  })
  render(<MemoryRouter initialEntries={['/investigate?project=project&run=run']}><InvestigatePage /></MemoryRouter>)
  for (const status of ['verified_digest', 'capture_available', 'captured_unverified', 'authority_changed', 'replay_required']) {
    expect(await screen.findByText(status)).toBeInTheDocument()
  }
  expect(vi.mocked(request).mock.calls.some(([path]) => path.endsWith('/slice'))).toBe(false)
})
