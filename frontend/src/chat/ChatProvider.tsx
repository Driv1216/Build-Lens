import { useCallback, useRef, useState, type ReactNode } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import type { AskResponse, getGeneration } from '../api/ask'
import { keepResult, sayInChat, type Chat, type Options, type Turn } from '../api/chats'
import { isAbort } from '../api/http'
import { keys } from '../api/keys'
import { useProject } from '../project/context'
import { ChatContext, type ChatActions, type Work } from './context'
import { actionOf, choose, mentioned } from './route'
import { known, START, type Started } from './work'

/** Sends messages, does what they start, and keeps the conversation. It outlives the page that sent them. */
export function ChatProvider({ children }: { children: ReactNode }) {
  const client = useQueryClient()
  const { projectId, project, snapshotId } = useProject()
  const [work, setWork] = useState<ReadonlyMap<string, Work>>(new Map())
  const [unsaved, setUnsaved] = useState<ReadonlyMap<string, unknown>>(new Map())
  const offline = useRef(new Map<string, unknown>())
  const writes = useRef(new Map<string, Promise<void>>())
  const running = useRef(new Map<string, AbortController>())
  const options = useRef(new Map<string, Options>())

  const mark = useCallback((turn: string, state: Work | null) => setWork(current => {
    const next = new Map(current)
    if (state) next.set(turn, state)
    else next.delete(turn)
    return next
  }), [])
  const edit = useCallback((chat: string, change: (value: Chat) => Chat) => {
    client.setQueryData<Chat>(keys.chat(projectId, chat), value => value && change(value))
  }, [client, projectId])

  /** Writes go out in the order they happened. After one fails the chat stays in this tab until it is saved again. */
  const write = useCallback((chat: string, task: () => Promise<unknown>) => {
    const next = (writes.current.get(chat) ?? Promise.resolve()).then(async () => {
      if (offline.current.has(chat)) return
      try {
        await task()
        void client.invalidateQueries({ queryKey: keys.chats(projectId), exact: true })
      } catch (error) {
        offline.current.set(chat, error)
        setUnsaved(new Map(offline.current))
      }
    })
    writes.current.set(chat, next)
  }, [client, projectId])

  const finish = useCallback((chat: string, turn: string, result: Started) => {
    if (!result.record && !result.detail) return
    edit(chat, value => ({ ...value, turns: value.turns.map(item => item.id === turn ? { ...item, ...result } : item) }))
    write(chat, () => keepResult(projectId, chat, turn, result))
  }, [edit, write, projectId])

  const start = useCallback((chat: string, turn: Turn) => {
    if (running.current.has(turn.id)) return
    const stored = turn.detail && 'snapshot' in turn.detail ? turn.detail : null
    const chosen = options.current.get(turn.id) ?? stored ?? { snapshot: snapshotId, profile: 'local', ...mentioned(turn.message, project?.root_path) }
    const controller = new AbortController()
    running.current.set(turn.id, controller)
    mark(turn.id, { state: 'working' })
    START[turn.kind]({ client, project: projectId, signal: controller.signal }, turn, chosen).then(result => {
      finish(chat, turn.id, result)
      mark(turn.id, null)
    }, (error: unknown) => mark(turn.id, isAbort(error) ? null : { state: 'failed', error })).finally(() => running.current.delete(turn.id))
  }, [client, projectId, project, snapshotId, finish, mark])

  /** Shows the turn at once, saves it, and puts a new chat in the cache before its page opens. */
  const append = useCallback((chat: string | null, turn: Turn): string => {
    const id = chat ?? crypto.randomUUID()
    if (chat) edit(chat, value => ({ ...value, turns: [...value.turns, turn] }))
    else client.setQueryData<Chat>(keys.chat(projectId, id), { id, title: turn.message.trim().split('\n')[0].slice(0, 80), created_at: turn.created_at, updated_at: turn.created_at, turns: [turn] })
    write(id, () => sayInChat(projectId, id, turn))
    return id
  }, [client, projectId, edit, write])

  const value: ChatActions = {
    work, unsaved, start,
    send(chat, { text, mode, files, profile }) {
      const written = mentioned(text, project?.root_path)
      const canAsk = client.getQueryData<Awaited<ReturnType<typeof getGeneration>>>(['generation'])?.configured ?? true
      const action = actionOf(mode === 'auto' ? choose(text, canAsk).mode : mode)
      const chosen: Options = { snapshot: snapshotId, profile, names: written.names, locators: files }
      const turn: Turn = { id: crypto.randomUUID(), message: text, mode, kind: action.kind, record: null, detail: action.kind === 'ask' ? null : chosen, created_at: new Date().toISOString() }
      const id = append(chat, turn)
      mark(turn.id, { state: 'working' })
      void known(projectId, snapshotId, written.locators.filter(path => !files.includes(path)), new AbortController().signal).then(paths => {
        options.current.set(turn.id, { ...chosen, locators: [...new Set([...files, ...paths])].slice(0, 16) })
        start(id, turn)
      })
      return id
    },
    add(chat, text, kind, record) {
      const turns = client.getQueryData<Chat>(keys.chat(projectId, chat))?.turns ?? []
      const there = turns.find(item => item.record === record)
      if (there) document.getElementById(`turn-${there.id}`)?.scrollIntoView({ block: 'start' })
      else append(chat, { id: crypto.randomUUID(), message: text, mode: 'auto', kind, record, detail: null, created_at: new Date().toISOString() })
    },
    stop: turn => { running.current.get(turn)?.abort(); mark(turn, null) },
    settle: (chat, turn, record) => finish(chat, turn, { record }),
    save(chat) {
      const turns = client.getQueryData<Chat>(keys.chat(projectId, chat))?.turns ?? []
      offline.current.delete(chat)
      setUnsaved(new Map(offline.current))
      for (const turn of turns) {
        write(chat, () => sayInChat(projectId, chat, turn))
        if (turn.kind === 'ask' && turn.detail) write(chat, () => keepResult(projectId, chat, turn.id, { detail: turn.detail as AskResponse }))
      }
    },
  }
  return <ChatContext value={value}>{children}</ChatContext>
}
