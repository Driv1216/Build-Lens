import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import App from './App'
import { ENTRY, OTHER, PROJECT, earlier, ledger, readyLedger, snapshot, stages } from './test/data'
import { address, renderApp } from './test/render'
import { refuse, reply, type StubRequest } from './test/server'

const home = `/p/${PROJECT}`
const openTool = async (name: string) => {
  await userEvent.click(screen.getByRole('button', { name: 'Tools' }))
  await userEvent.click(await screen.findByRole('menuitemradio', { name }))
}
const heading = (name: string | RegExp) => screen.findByRole('heading', { level: 1, name })

describe('projects', () => {
  it('lists projects and opens a created one', async () => {
    const created = { id: '99999999-9999-4999-8999-999999999999', name: 'New', root_path: '/work/new', created_at: snapshot.scan_completed_at, updated_at: '' }
    const { server } = renderApp('/', { 'POST /projects': reply(201, created) })
    expect(await screen.findByText('Orders service')).toBeInTheDocument()
    await userEvent.type(screen.getByLabelText('Name'), 'New')
    await userEvent.type(screen.getByLabelText('Repository folder'), '/work/new')
    await userEvent.click(screen.getByRole('button', { name: 'Add project' }))
    await waitFor(() => expect(address()).toBe(`/p/${created.id}`))
    expect(server.called('POST', '/projects')[0].body).toEqual({ name: 'New', root_path: '/work/new' })
  })

  it('keeps the list when creating fails', async () => {
    renderApp('/', { 'POST /projects': refuse(422, 'PROJECT_ROOT_INVALID', { message: 'The folder does not exist.' }) })
    await screen.findByText('Orders service')
    await userEvent.type(screen.getByLabelText('Name'), 'New')
    await userEvent.type(screen.getByLabelText('Repository folder'), '/nowhere')
    await userEvent.click(screen.getByRole('button', { name: 'Add project' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('The folder does not exist.')
    expect(screen.getByText('Orders service')).toBeInTheDocument()
    expect(screen.getByLabelText('Repository folder')).toHaveValue('/nowhere')
  })

  it('says so when the API does not respond', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')))
    render(<App />)
    await act(() => vi.advanceTimersByTimeAsync(5000))
    expect(await screen.findByRole('alert')).toHaveTextContent('BuildLens did not respond. Check that the local API is running.')
  })
})

describe('readiness', () => {
  it('recommends exactly one next action and runs only that stage', async () => {
    const { server } = renderApp(`${home}/setup`, { 'POST /projects/:project/snapshots/:snapshot/semantic/catalog': {} })
    const next = await screen.findByRole('region', { name: 'Next step' })
    expect(await within(next).findByText('Next: build the catalog.')).toBeInTheDocument()
    expect(document.querySelectorAll('.btn-primary')).toHaveLength(1)
    await userEvent.click(within(next).getByRole('button', { name: 'Build the catalog' }))
    await waitFor(() => expect(server.calls.filter(call => call.method === 'POST')).toHaveLength(1))
    await waitFor(() => expect(server.called('GET', `/projects/${PROJECT}/pipeline`).length).toBeGreaterThan(1))
  })

  it('does not cancel a running stage when another one starts and finishes', async () => {
    let finish: (value: unknown) => void = () => undefined
    const { server } = renderApp(`${home}/setup`, {
      'GET /projects/:project/pipeline': { ...ledger, stages: stages({ catalog: { state: 'stale' }, flow_evidence: { state: 'stale' } }) },
      'POST /projects/:project/snapshots/:snapshot/semantic/catalog': () => new Promise(resolve => { finish = resolve }),
      'POST /projects/:project/snapshots/:snapshot/flow/evidence': {},
    })
    const aborted = vi.fn()
    const real = server.fetch
    vi.stubGlobal('fetch', (input: RequestInfo, init?: RequestInit) => {
      if (init?.method === 'POST') init.signal?.addEventListener('abort', aborted)
      return real(input, init)
    })
    await userEvent.click(await screen.findByRole('button', { name: 'Build the catalog' }))
    await userEvent.click(screen.getByRole('button', { name: 'Extract flow evidence' }))
    await waitFor(() => expect(server.called('POST', /flow\/evidence$/)).toHaveLength(1))
    expect(within(screen.getByRole('listitem', { name: 'Catalog' })).getByText('Running')).toBeInTheDocument()
    await act(async () => { finish({}) })
    await waitFor(() => expect(within(screen.getByRole('listitem', { name: 'Catalog' })).queryByText('Running')).not.toBeInTheDocument())
    expect(aborted).not.toHaveBeenCalled()
  })

  it('goes from a new snapshot to flows without a reload', async () => {
    let taken = false
    const { server } = renderApp(`${home}/setup`, {
      'GET /projects/:project/snapshots/latest': () => taken ? snapshot : refuse(404, 'SNAPSHOT_NOT_FOUND'),
      'GET /projects/:project/pipeline': () => taken ? readyLedger : { ...ledger, snapshot: null, stages: stages(Object.fromEntries(readyLedger.stages.map(item => [item.stage, { state: 'missing', run_id: null, outcome: null, waiting_on: item.requires }]))) },
      'POST /projects/:project/snapshots': () => { taken = true; return reply(201, snapshot) },
    })
    await userEvent.click(await screen.findByRole('button', { name: 'Take a snapshot' }))
    await userEvent.click(await screen.findByRole('link', { name: 'Open flows' }))
    expect(await heading('Flows')).toBeInTheDocument()
    await userEvent.click(await screen.findByRole('button', { name: /POST \/api\/orders/ }))
    await waitFor(() => expect(server.called('GET', /flow\/trace$/)[0].query.get('entry')).toBe(ENTRY))
    expect(new URL(address(), 'http://x').searchParams.get('entry')).toBe(ENTRY)
  })

  it('reads each stage when the server has no ledger', async () => {
    const { server } = renderApp(`${home}/setup`, { 'GET /projects/:project/pipeline': reply(404, { detail: 'Not Found' }) })
    await waitFor(() => expect(server.called('GET', /structure\/status$/).length).toBeGreaterThan(0))
    expect(screen.queryByRole('button', { name: 'Check for changes' })).not.toBeInTheDocument()
  })
})

describe('shell', () => {
  it('moves an old address to the project in it, keeping the rest', async () => {
    renderApp(`/flows?project=${PROJECT}&entry=${encodeURIComponent(ENTRY)}&view=lanes`)
    expect(await heading('Flows')).toBeInTheDocument()
    expect(address()).toBe(`${home}/flows?entry=${encodeURIComponent(ENTRY)}&view=lanes`)
  })

  it.each([['/nothing'], [`${home}/nothing`]])('explains the unknown address %s', async path => {
    renderApp(path)
    expect(await heading('Page not found')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'See all projects' })).toBeInTheDocument()
  })

  it('sets the title and moves focus to the heading after navigation, not on load', async () => {
    renderApp(home)
    const first = await heading('New task')
    expect(first).not.toHaveFocus()
    await openTool('Flows')
    const next = await heading('Flows')
    await waitFor(() => expect(next).toHaveFocus())
    expect(document.title).toBe('Flows · Orders service · BuildLens')
  })

  it('keeps the shell when a page throws, and recovers by moving away', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined)
    renderApp(`${home}/flows`, { 'GET /projects/:project/snapshots/:snapshot/flow/entries': { items: 'not a list' } })
    expect(await screen.findByRole('heading', { name: 'This page stopped working' })).toBeInTheDocument()
    await userEvent.click(screen.getByRole('link', { name: 'New task' }))
    expect(await heading('New task')).toBeInTheDocument()
  })

  it('offers a newer snapshot and never switches by itself', async () => {
    let latest = earlier
    const { client } = renderApp(`${home}/flows`, { 'GET /projects/:project/snapshots/latest': () => latest })
    await screen.findByRole('button', { name: /^Snapshot #11 \(latest\)/ })
    latest = snapshot
    await act(() => client.invalidateQueries({ queryKey: ['project', PROJECT, 'snapshots'] }))
    expect(await screen.findByText('Snapshot #12 is available. This page still shows the earlier one.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /^Snapshot #11/ })).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Show snapshot #12' }))
    expect(await screen.findByRole('button', { name: /^Snapshot #12 \(latest\)/ })).toBeInTheDocument()
  })

  it('pins an older snapshot in the address and carries it between pages', async () => {
    renderApp(home)
    await userEvent.click(await screen.findByRole('button', { name: /^Snapshot #12 \(latest\)/ }))
    await userEvent.click(await screen.findByRole('button', { name: /#11/ }))
    expect(await screen.findByRole('button', { name: /^Snapshot #11 \(latest is #12\)/ })).toBeInTheDocument()
    expect(address()).toBe(`${home}?snapshot=${earlier.id}`)
    await openTool('Flows')
    expect(address()).toBe(`${home}/flows?snapshot=${earlier.id}`)
  })

  it('switches project on the same page', async () => {
    renderApp(`${home}/plan`)
    await userEvent.click(await screen.findByRole('button', { name: 'Project Orders service' }))
    await userEvent.click(screen.getByRole('button', { name: /Billing/ }))
    await waitFor(() => expect(address()).toBe(`/p/${OTHER}/plan`))
  })

  it('opens the palette from the keyboard, goes to a page, and only ever reads', async () => {
    const { server } = renderApp(home)
    await heading('New task')
    fireEvent.keyDown(window, { key: 'k', ctrlKey: true })
    const box = await screen.findByRole('combobox', { name: 'Search tasks, tools and code' })
    await userEvent.type(box, 'code map')
    await waitFor(() => expect(within(screen.getByRole('listbox')).getAllByRole('option')[0]).toHaveTextContent('Code map'))
    await userEvent.keyboard('{Enter}')
    await waitFor(() => expect(address()).toBe(`${home}/architecture`))
    expect(server.calls.every((call: StubRequest) => call.method === 'GET')).toBe(true)
  })
})
