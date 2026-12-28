import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import type { Chat } from '../api/chats'
import * as data from '../test/data'
import { address, renderApp } from '../test/render'
import { refuse, reply, type StubRequest, type StubRoutes } from '../test/server'

const home = `/p/${data.PROJECT}`
const thread = `${home}/chat/${data.CHAT}`
const box = async () => {
  const area = await screen.findByRole('textbox', { name: 'Message' })
  // It opens once the snapshot is known.
  await waitFor(() => expect(area).toBeEnabled())
  return area
}
const sentTurns = (calls: StubRequest[]) => calls.map(call => call.body as { chat: string; turn: string; message: string; mode: string; kind: string; detail: unknown })

/** Keeps what is sent to it, as the server does. */
function chats(first: Chat[] = []): StubRoutes {
  const kept = new Map(first.map(item => [item.id, item]))
  return {
    'GET /projects/:project/chats': () => [...kept.values()],
    'GET /projects/:project/chats/:chat': ({ params }: StubRequest) => kept.get(params.chat) ?? refuse(404, 'CHAT_NOT_FOUND'),
    'POST /projects/:project/chats': ({ body }: StubRequest) => {
      const { chat, turn, ...rest } = body as { chat: string; turn: string } & Omit<Chat['turns'][number], 'id' | 'created_at'>
      const now = kept.get(chat) ?? { id: chat, title: rest.message, created_at: '', updated_at: '', turns: [] }
      const next = { ...now, turns: [...now.turns.filter(item => item.id !== turn), { id: turn, created_at: '', ...rest }] }
      kept.set(chat, next)
      return next
    },
    'POST /projects/:project/chats/:chat/turns/:turn/result': ({ params }: StubRequest) => kept.get(params.chat),
  }
}
const investigates: StubRoutes = { 'POST /projects/:project/investigations': reply(201, data.investigation) }

describe('a new task', () => {
  it('starts what the words ask for, says why, and keeps the conversation', async () => {
    const { server } = renderApp(home, { ...chats(), ...investigates })
    await userEvent.type(await box(), 'Why does create_order store twice?{Enter}')
    await waitFor(() => expect(address()).toMatch(new RegExp(`^${home}/chat/`)))
    expect(await screen.findByText(/Chosen because/)).toBeInTheDocument()
    await waitFor(() => expect(server.called('POST', /\/result$/)).toHaveLength(1))

    const [sent] = sentTurns(server.called('POST', `/projects/${data.PROJECT}/chats`))
    expect(sent).toMatchObject({ mode: 'auto', kind: 'investigation', detail: { snapshot: data.snapshot.id, names: ['create_order'], profile: 'local' } })
    expect(server.called('POST', /\/result$/)[0].body).toMatchObject({ record: data.investigation.id })
    // Local work only: nothing may be sent to a model without a choice.
    expect(server.called('POST', /\/investigations$/)[0].body).toMatchObject({ intent: { profile: 'local', model_opt_in: false } })
  })

  it('answers a question with the cited answer and keeps it', async () => {
    const { server } = renderApp(home, chats())
    await userEvent.type(await box(), 'What does create_order do?{Enter}')
    await waitFor(() => expect(server.called('POST', /\/ask$/)).toHaveLength(1))
    await waitFor(() => expect(server.called('POST', /\/result$/)).toHaveLength(1))
    expect(server.called('POST', /\/result$/)[0].body).toHaveProperty('detail.answer')
    expect(sentTurns(server.called('POST', `/projects/${data.PROJECT}/chats`))[0]).toMatchObject({ kind: 'ask', detail: null })
  })

  it('uses the action a person picks with the slash, over its own choice', async () => {
    const { server } = renderApp(home, { ...chats(), 'POST /projects/:project/plans': reply(201, data.planSummary) })
    const area = await box()
    await userEvent.type(area, '/plan')
    expect(within(screen.getByRole('listbox', { name: 'Actions' })).getAllByRole('option')).toHaveLength(1)
    await userEvent.keyboard('{Enter}')
    expect(screen.getByRole('button', { name: 'Action: Plan' })).toBeInTheDocument()
    await userEvent.type(area, 'Why does create_order store twice?{Enter}')
    await waitFor(() => expect(server.called('POST', /\/plans$/)).toHaveLength(1))
    expect(server.called('POST', /\/investigations$/)).toHaveLength(0)
  })

  it('never starts a Build from a message', async () => {
    const { server } = renderApp(home, chats())
    await userEvent.type(await box(), '/build')
    await userEvent.keyboard('{Enter}')
    await userEvent.type(await box(), 'Reject duplicate orders{Enter}')
    await screen.findByText(/A Build starts from a plan you approve/)
    expect(server.calls.filter(call => call.method === 'POST' && /\/(builds|plans)/.test(call.path) && !/\/chats/.test(call.path)).map(call => call.path)).not.toContain(`/projects/${data.PROJECT}/builds`)
  })
})

describe('a conversation', () => {
  it('opens from the server and lists its work once', async () => {
    renderApp(thread)
    expect(await screen.findByRole('heading', { level: 1, name: data.chat.title })).toBeInTheDocument()
    const side = screen.getByRole('navigation', { name: 'Project' })
    expect(await within(side).findAllByRole('link', { name: new RegExp(data.chat.title.replace('?', '\\?')) })).toHaveLength(1)
  })

  it('stays on screen when it cannot be saved, says so, and saves everything on retry', async () => {
    let broken = true
    const routes = chats([data.chat])
    const keep = routes['POST /projects/:project/chats'] as (request: StubRequest) => unknown
    const { server } = renderApp(thread, { ...routes, ...investigates, 'POST /projects/:project/chats': (request: StubRequest) => broken ? refuse(503, 'DATABASE_UNAVAILABLE') : keep(request) })
    await userEvent.type(await box(), 'Why does it fail again?{Enter}')
    expect(await screen.findByText('This conversation is only in this tab.')).toBeInTheDocument()
    expect(screen.getByText('Why does it fail again?')).toBeInTheDocument()
    broken = false
    server.calls.length = 0
    await userEvent.click(screen.getByRole('button', { name: 'Save it again' }))
    await waitFor(() => expect(sentTurns(server.called('POST', `/projects/${data.PROJECT}/chats`)).map(item => item.message)).toEqual([data.chat.title, 'Why does it fail again?']))
    await waitFor(() => expect(screen.queryByText('This conversation is only in this tab.')).not.toBeInTheDocument())
  })

  it('shows why work did not start, and starts the same turn again', async () => {
    let broken = true
    const { server } = renderApp(thread, { ...chats([data.chat]), 'POST /projects/:project/investigations': () => broken ? refuse(503, 'DATABASE_UNAVAILABLE') : reply(201, data.investigation) })
    await userEvent.type(await box(), 'Why does it fail again?{Enter}')
    expect(await screen.findByText('This did not start.')).toBeInTheDocument()
    broken = false
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    await waitFor(() => expect(server.called('POST', /\/result$/)).toHaveLength(1))
    const requests = server.called('POST', /\/investigations$/).map(call => call.headers['idempotency-key'] ?? JSON.stringify(call.body))
    expect(new Set(requests).size).toBe(1)
  })

  it('shows an impact result that the server had no time to keep, and does not record it', async () => {
    const { server } = renderApp(home, {
      ...chats(), 'POST /projects/:project/impact/interpret': { candidate: null, targets: [], unknowns: [] },
      'GET /projects/:project/snapshots/:snapshot/semantic/entities': { ...data.entities, items: data.entities.items.filter(item => item.name === 'create_order').slice(0, 1) },
      'POST /projects/:project/impact/analyses': { ...data.impactReport, retained: false },
    })
    await userEvent.type(await box(), 'What could break if I change create_order?{Enter}')
    expect(await screen.findByText(/there was none left to store it/)).toBeInTheDocument()
    expect(server.called('POST', /\/result$/)).toHaveLength(0)
  })

  it('waits for its turn when the impact service is busy with another report', async () => {
    let asked = 0
    const turn = { ...data.chat.turns[0], kind: 'impact' as const, mode: 'impact' as const, record: data.impactReport.result_digest }
    renderApp(thread, { ...chats([{ ...data.chat, turns: [turn] }]), 'GET /projects/:project/impact/analyses/:report': () => asked++ ? data.impactReport : refuse(409, 'IMPACT_BUSY') })
    expect(await screen.findByText('Some evidence is missing', undefined, { timeout: 3000 })).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('asks before deleting', async () => {
    const { server } = renderApp(thread, { 'POST /projects/:project/chats/:chat/delete': reply(204, null) })
    await userEvent.click(await screen.findByRole('button', { name: 'Task options' }))
    await userEvent.click(screen.getByRole('menuitem', { name: 'Delete' }))
    expect(server.called('POST', /\/delete$/)).toHaveLength(0)
    expect(await screen.findByRole('dialog', { name: 'Delete this task?' })).toBeInTheDocument()
    await act(async () => screen.getByRole('button', { name: 'Keep it' }).click())
    expect(server.called('POST', /\/delete$/)).toHaveLength(0)
  })
})
