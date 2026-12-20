import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { expect, it, vi } from 'vitest'
import { request } from '../../api/client'
import { PlanPage } from './PlanPage'

vi.mock('../../api/client', async original => ({
  ...(await original<typeof import('../../api/client')>()),
  request: vi.fn(),
}))

it('revises retained intent while preserving existing requirement identity and hardness', async () => {
  const intent = {
    snapshot_id: 'snapshot',
    objective: 'Keep older clients compatible',
    requirements: [],
    constraints: [{ id: 'stable-preference', text: 'Prefer two rollout windows', hard: false, family: 'api' }],
    locators: [],
    symbols: [],
    baseline: [{ kind: 'contract', target: 'v1', property: 'available', value: true }],
  }
  const content = {
    intent, draft: { strategies: [], decisions: [], assumptions: [] },
    evidence: [], receipts: [], assertions: [], analysis: [], checks: [], order: {}, obligations: [], gaps: [],
  }
  vi.mocked(request).mockImplementation(async path => {
    if (path === '/projects') return [{ id: 'project', name: 'Test repository' }]
    if (path.endsWith('/plans')) return [{ id: 'plan', objective: intent.objective }]
    if (path.endsWith('/revisions')) return [{ id: 'revision', digest: 'abcd', created_at: '2026-01-01' }]
    if (path.endsWith('/revision')) return {
      revision: { ...content, id: 'revision', completeness: 'qualified', analytical_validity: 'qualified' },
      digest: 'abcd', approval: 'unapproved', freshness: 'current',
    }
    if (path.endsWith('/revise')) return { ...content, id: 'plan', status: 'new', candidates: [], provider_activity: [] }
    if (path.endsWith('/plan')) return { ...content, status: 'published', id: 'plan', candidates: [], provider_activity: [] }
    if (path.includes('/snapshots')) return { id: 'snapshot' }
    throw new Error(`Unexpected request ${path}`)
  })
  render(<MemoryRouter initialEntries={['/plan?project=project&snapshot=snapshot&plan=plan&revision=revision']}>
    <PlanPage />
  </MemoryRouter>)
  fireEvent.click(await screen.findByRole('button', { name: 'Revise from this plan' }))
  expect(screen.getByLabelText('Required')).not.toBeChecked()
  fireEvent.change(screen.getByLabelText('Engineering objective'), { target: { value: 'Update the rollout' } })
  fireEvent.click(screen.getByRole('button', { name: 'Create revision draft' }))
  await waitFor(() => {
    const call = vi.mocked(request).mock.calls.find(([path]) => path.endsWith('/revise'))
    expect(call).toBeDefined()
    expect(JSON.parse(String(call?.[1]?.body))).toMatchObject({
      parent: 'revision',
      intent: { ...intent, objective: 'Update the rollout' },
    })
  })
})
