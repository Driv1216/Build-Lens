import { createContext, useContext } from 'react'
import { useNavigate } from 'react-router'
import type { Kind, Mode, Options, Turn } from '../api/chats'
import { useLink } from '../components/evidence/useLink'
import type { PageId } from '../routes'

export type Work = { state: 'working' } | { state: 'failed'; error: unknown }
export type Message = { text: string; mode: Mode; files: string[]; profile: Options['profile'] }

export type ChatActions = {
  /** What each message is doing now, by turn. A turn that is not here is at rest. */
  work: ReadonlyMap<string, Work>
  /** Conversations that exist only in this tab, with the reason. */
  unsaved: ReadonlyMap<string, unknown>
  /** Adds a message and starts its work. Without a chat it opens a new one. Gives the chat back. */
  send: (chat: string | null, message: Message) => string
  /** Adds a record that a button in the conversation made. */
  add: (chat: string, text: string, kind: Kind, record: string) => void
  start: (chat: string, turn: Turn) => void
  stop: (turn: string) => void
  settle: (chat: string, turn: string, record: string) => void
  save: (chat: string) => void
}
export const ChatContext = createContext<ChatActions | null>(null)
export function useChatActions(): ChatActions {
  const value = useContext(ChatContext)
  if (!value) throw new Error('useChatActions needs a ChatProvider')
  return value
}

/** The conversation around a record, when there is one. */
export const ThreadContext = createContext<{ chat: string; turns: Turn[] } | null>(null)

const PAGE: Record<'plan' | 'build', { page: PageId; query: 'plan' | 'run' }> = { plan: { page: 'plan', query: 'plan' }, build: { page: 'build', query: 'run' } }

/** Opens a plan or a Build that was just made: in the conversation it came from, or on its own page. */
export function useOpenRecord(): (kind: 'plan' | 'build', record: string, text: string) => void {
  const thread = useContext(ThreadContext)
  const actions = useContext(ChatContext)
  const navigate = useNavigate()
  const link = useLink()
  return (kind, record, text) => {
    if (thread && actions) actions.add(thread.chat, text, kind, record)
    else void navigate(link(PAGE[kind].page, { [PAGE[kind].query]: record }))
  }
}
