import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { OTHER, PROJECT, RUN, session } from '../test/data'
import { renderApp } from '../test/render'
import { defaultRoutes, paired, refuse, reply } from '../test/server'

const build = `/p/${PROJECT}/build?run=${RUN}`
const CURRENT = 'GET /build-sessions/current'
const LATEST = 'GET /projects/:project/snapshots/latest'
const LEDGER = 'GET /projects/:project/pipeline'

describe('a server that requires pairing for everything', () => {
  it.each(['/', `/p/${PROJECT}`])('pairs from %s and then loads what was refused', async path => {
    const refused = refuse(401, 'API_PAIRING_REQUIRED')
    const { server } = renderApp(path, { [CURRENT]: refused, 'GET /projects': refused, [LATEST]: refused, [LEDGER]: refused })
    server.set({ 'POST /build-sessions/activate': () => {
      server.set({ ...paired, 'GET /projects': defaultRoutes['GET /projects'], [LATEST]: defaultRoutes[LATEST], [LEDGER]: defaultRoutes[LEDGER] })
      return session
    } })
    await userEvent.click(await screen.findByRole('button', { name: 'Pair this browser' }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText('Pairing code'), 'single-use')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Pair browser' }))
    expect((await screen.findAllByText('Orders service')).length).toBeGreaterThan(0)
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument())
  })
})

describe('session gate', () => {
  it('shows the command and a form when unpaired, and nothing from the server', async () => {
    const { server } = renderApp(build)
    expect(await screen.findByRole('heading', { name: 'Pair this browser' })).toBeInTheDocument()
    expect(screen.getByLabelText('Pairing command')).toHaveTextContent(`buildlens build pair ${PROJECT}`)
    expect(server.called('GET', /\/builds\//)).toHaveLength(0)
  })

  it('names the settings when the server has pairing turned off, and offers no pairing', async () => {
    renderApp(build, { [CURRENT]: refuse(503, 'BUILD_DISABLED') })
    expect(await screen.findByText('BUILDLENS_BUILD_ENABLED=true')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /pair/i })).not.toBeInTheDocument()
  })

  it('asks which project to use when paired with another one', async () => {
    const { server } = renderApp(build, { [CURRENT]: { ...session, project: OTHER } })
    expect(await screen.findByRole('link', { name: 'Switch to Billing' })).toHaveAttribute('href', `/p/${OTHER}/build`)
    expect(screen.getByRole('button', { name: 'Pair with Orders service' })).toBeInTheDocument()
    expect(server.called('GET', /\/builds\//)).toHaveLength(0)
  })

  it('offers a retry when the check itself fails', async () => {
    const { server } = renderApp(build, { [CURRENT]: reply(500, null) })
    expect(await screen.findByText('The pairing could not be checked.')).toBeInTheDocument()
    server.set(paired)
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText('app/orders/service.py')).toBeInTheDocument()
  })

  it('pairs, clears the code, and sends the token with the next mutation', async () => {
    const { server } = renderApp(build, {
      'POST /build-sessions/activate': session,
      'POST /projects/:project/builds/:run/approve': {},
    })
    await userEvent.type(await screen.findByLabelText('Pairing code'), 'single-use')
    await userEvent.click(screen.getByRole('button', { name: 'Pair browser' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Review the grant' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Approve this grant' }))
    await waitFor(() => expect(server.called('POST', /approve$/)).toHaveLength(1))
    expect(server.called('POST', /approve$/)[0].headers['x-build-csrf']).toBe('csrf-1')
    expect(document.body.innerHTML).not.toContain('single-use')
  })

  it('removes everything read under a session the server no longer accepts, and never repeats the mutation', async () => {
    const { server } = renderApp(build, { ...paired, 'POST /projects/:project/builds/:run/approve': () => {
      server.set({ [CURRENT]: refuse(401, 'BUILD_OPERATOR_REQUIRED') })
      return refuse(403, 'BUILD_OPERATOR_SESSION_REQUIRED')
    } })
    await userEvent.click(await screen.findByRole('button', { name: 'Review the grant' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Approve this grant' }))
    expect(await screen.findByText(/The pairing ended/)).toBeInTheDocument()
    expect(screen.queryByText('app/orders/service.py')).not.toBeInTheDocument()
    expect(server.called('POST', /approve$/)).toHaveLength(1)
  })

  it('ends the session at its deadline and purges paired queries', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const { client } = renderApp(build, { [CURRENT]: { ...session, expires_in_seconds: 90 } })
    expect(await screen.findByText('app/orders/service.py')).toBeInTheDocument()
    client.setQueryData(['paired', PROJECT, 'secret'], 'private')
    expect(screen.getByText(/The browser pairing ends in/)).toBeInTheDocument()
    await act(() => vi.advanceTimersByTimeAsync(91_000))
    expect(await screen.findByText(/The pairing ended/)).toBeInTheDocument()
    expect(client.getQueryData(['paired', PROJECT, 'secret'])).toBeUndefined()
  })

  it('disconnects without calling it an expiry', async () => {
    const { server } = renderApp(build, { ...paired, 'POST /build-sessions/revoke': {} })
    await userEvent.click(await screen.findByRole('button', { name: /^Paired/ }))
    await userEvent.click(screen.getByRole('button', { name: 'Disconnect' }))
    expect(await screen.findByRole('heading', { name: 'Pair this browser' })).toBeInTheDocument()
    expect(screen.queryByText(/The pairing ended/)).not.toBeInTheDocument()
    expect(server.called('POST', '/build-sessions/revoke')).toHaveLength(1)
  })
})
