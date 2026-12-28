import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { PROJECT, job, ledger, pipelinePlan } from '../test/data'
import { renderApp } from '../test/render'
import { reply } from '../test/server'

const home = `/p/${PROJECT}/setup`
const LEDGER = 'GET /projects/:project/pipeline'
const JOBS = 'GET /projects/:project/jobs'
const enabled = {
  [LEDGER]: { ...ledger, jobs_enabled: true },
  [JOBS]: { items: [], next_cursor: null },
  'GET /workers': { workers: [], classes: [] },
}

describe('background jobs', () => {
  it.each([
    ['are off', { [LEDGER]: { ...ledger, jobs_enabled: false } }],
    ['are absent', { [LEDGER]: reply(404, { detail: 'Not Found' }) }],
  ])('show no control when they %s', async (_name, routes) => {
    const { server } = renderApp(home, routes)
    await screen.findByRole('heading', { name: 'Setup' })
    await waitFor(() => expect(server.called('GET', /pipeline$/)).toHaveLength(1))
    expect(screen.queryByRole('button', { name: /^Jobs/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Run the pipeline' })).not.toBeInTheDocument()
    expect(server.called('GET', /\/jobs$/)).toHaveLength(0)
  })

  it('say what to do when no worker is running, and cancel on request', async () => {
    const waiting = job({ state: 'ready', waiting_reason: 'no_worker' })
    const { server } = renderApp(home, { ...enabled, [JOBS]: { items: [waiting], next_cursor: null }, 'POST /projects/:project/jobs/:job/cancel': waiting })
    await userEvent.click(await screen.findByRole('button', { name: 'Jobs 1 unfinished' }))
    expect(await screen.findByText('No worker running')).toBeInTheDocument()
    expect(screen.getByText('buildlens worker')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Cancel Catalog' }))
    await waitFor(() => expect(server.called('POST', /cancel$/)[0].body).toEqual({ request: expect.any(String) }))
  })

  it('poll while a job runs and stop when it ends, refreshing readiness', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    let state: 'running' | 'succeeded' = 'running'
    const { server } = renderApp(home, { ...enabled, [JOBS]: () => ({ items: [job({ state, created_at: new Date().toISOString(), started_at: new Date().toISOString() })], next_cursor: null }) })
    await screen.findByRole('button', { name: 'Jobs 1 unfinished' })
    const before = server.called('GET', /\/pipeline$/).length
    state = 'succeeded'
    await act(() => vi.advanceTimersByTimeAsync(1500))
    expect(await screen.findByRole('button', { name: 'Jobs' })).toBeInTheDocument()
    await waitFor(() => expect(server.called('GET', /\/pipeline$/).length).toBeGreaterThan(before))
    const reads = server.called('GET', /\/jobs$/).length
    await act(() => vi.advanceTimersByTimeAsync(20_000))
    expect(server.called('GET', /\/jobs$/)).toHaveLength(reads)
  })
})

describe('run the pipeline', () => {
  const PLAN = 'POST /projects/:project/pipeline/plan'
  const RUN = 'POST /projects/:project/jobs/pipeline'

  it('shows the plan first and confirms exactly that digest', async () => {
    const { server } = renderApp(home, { ...enabled, [PLAN]: pipelinePlan, [RUN]: reply(202, { group: 'g', jobs: [job()] }) })
    await userEvent.click(await screen.findByRole('button', { name: 'Run the pipeline' }))
    const dialog = await screen.findByRole('dialog', { name: 'Bring this project up to date' })
    expect(await within(dialog).findByText('The repository matches the latest snapshot. 1 file could not be compared.')).toBeInTheDocument()
    expect(server.called('POST', /jobs\/pipeline$/)).toHaveLength(0)
    await userEvent.click(within(dialog).getByRole('button', { name: 'Run 3 stages' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(server.called('POST', /jobs\/pipeline$/)[0].body).toEqual({ request: expect.any(String), digest: pipelinePlan.digest, snapshot: 'keep', include_embeddings: false })
  })

  it('reuses the request after a lost answer, so nothing runs twice', async () => {
    const { server } = renderApp(home, { ...enabled, [PLAN]: pipelinePlan, [RUN]: reply(500, null) })
    await userEvent.click(await screen.findByRole('button', { name: 'Run the pipeline' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Run 3 stages' }))
    expect(await screen.findByText('The pipeline was not confirmed.')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Run 3 stages' }))
    await waitFor(() => expect(server.called('POST', /jobs\/pipeline$/)).toHaveLength(2))
    const [first, second] = server.called('POST', /jobs\/pipeline$/).map(call => (call.body as { request: string }).request)
    expect(second).toBe(first)
  })
})
