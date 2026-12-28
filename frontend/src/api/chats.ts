import type { AskResponse } from './ask'
import { http, segment } from './http'

export type Mode = 'auto' | 'ask' | 'explain' | 'investigate' | 'impact' | 'plan' | 'build' | 'debug' | 'review'
export type Kind = 'ask' | 'investigation' | 'impact' | 'plan' | 'build' | 'review'
/** What the message started with. Only questions keep their answer instead, because no other record holds it. */
export type Options = { snapshot: string; locators: string[]; names: string[]; profile: 'local' | 'standard' | 'deeper' }
export type Turn = {
  id: string; message: string; mode: Mode; kind: Kind
  /** The investigation, plan, report, Build or review that the message started. */
  record: string | null
  detail: Options | AskResponse | null
  created_at: string
}
export type Chat = { id: string; title: string; created_at: string; updated_at: string; turns: Turn[] }
export type ChatSummary = Omit<Chat, 'turns'> & { turns: { kind: Kind; record: string | null }[] }

const base = (project: string) => `/projects/${segment(project)}/chats`
const one = (project: string, chat: string) => `${base(project)}/${segment(chat)}`

/** The newest hundred. */
export const listChats = (project: string, signal?: AbortSignal) => http.get<ChatSummary[]>(base(project), { signal })
export const getChat = (project: string, chat: string, signal?: AbortSignal) => http.get<Chat>(one(project, chat), { signal })
/** Sending the same turn again changes nothing. The first turn creates the chat. */
export const sayInChat = (project: string, chat: string, turn: Omit<Turn, 'created_at'>) =>
  http.post<Chat>(base(project), { chat, turn: turn.id, message: turn.message, mode: turn.mode, kind: turn.kind, record: turn.record, detail: turn.kind === 'ask' ? null : turn.detail })
export const keepResult = (project: string, chat: string, turn: string, result: { record?: string; detail?: AskResponse }) =>
  http.post<Turn>(`${one(project, chat)}/turns/${segment(turn)}/result`, result)
export const renameChat = (project: string, chat: string, title: string) => http.post<unknown>(`${one(project, chat)}/rename`, { title })
export const deleteChat = (project: string, chat: string) => http.post<unknown>(`${one(project, chat)}/delete`, {})
