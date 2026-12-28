import { useQuery } from '@tanstack/react-query'
import { listChats, type Kind } from '../api/chats'
import { investigationHistory } from '../api/investigations'
import { keys } from '../api/keys'
import { getPlans } from '../api/planning'
import { useLink } from '../components/evidence/useLink'
import { visible } from '../components/evidence/visible'
import { runsKey } from '../components/investigate/runKeys'

export type TaskRow = { id: string; title: string; age: string; to: string; waiting: string | null }

/** Records that stop until a person decides something, and what they wait for. */
const WAITS: Partial<Record<Kind, Record<string, string>>> = {
  investigation: { awaiting_approval: 'A request to a model needs your approval', paused: 'Paused by you' },
  plan: { draft: 'A plan is ready to publish', awaiting_outbound: 'A request to a model needs your approval' },
}

export function age(since: string, now = Date.now()): string {
  const minutes = Math.max(0, Math.floor((now - new Date(since).getTime()) / 60_000))
  if (minutes < 1) return 'now'
  if (minutes < 60) return `${minutes}m`
  if (minutes < 1440) return `${Math.floor(minutes / 60)}h`
  return minutes < 43_200 ? `${Math.floor(minutes / 1440)}d` : `${Math.floor(minutes / 43_200)}mo`
}

/** The conversations of a project, then investigations and plans that were started on their own pages. */
export function useTasks(project: string) {
  const link = useLink()
  const chats = useQuery({ queryKey: keys.chats(project), queryFn: ({ signal }) => listChats(project, signal) })
  const plans = useQuery({ queryKey: keys.plans(project), queryFn: ({ signal }) => getPlans(project, signal) })
  const runs = useQuery({ queryKey: runsKey(project), queryFn: ({ signal }) => investigationHistory(project, signal) })
  const status = new Map([...(plans.data ?? []), ...(runs.data ?? [])].map(item => [item.id, item.status]))
  const waits = (kind: Kind, record: string | null) => WAITS[kind]?.[status.get(record ?? '') ?? ''] ?? null
  const used = new Set(chats.data?.flatMap(chat => chat.turns.map(turn => turn.record)))
  const all: TaskRow[] = (chats.data ?? []).map(chat => ({
    id: chat.id, title: visible(chat.title), age: age(chat.updated_at), to: link(`chat/${chat.id}`),
    waiting: chat.turns.map(turn => waits(turn.kind, turn.record)).find(Boolean) ?? null,
  }))
  const elsewhere: TaskRow[] = [
    ...(runs.data ?? []).map(item => ({ id: item.id, title: visible(item.question), age: '', to: link('investigate', { run: item.id }), waiting: waits('investigation', item.id) })),
    ...(plans.data ?? []).map(item => ({ id: item.id, title: visible(item.objective), age: '', to: link('plan', { plan: item.id, revision: item.status === 'published' ? item.parent : null }), waiting: waits('plan', item.id) })),
  ].filter(item => !used.has(item.id))
  return {
    waiting: [...all, ...elsewhere].filter(item => item.waiting), recent: all.filter(item => !item.waiting),
    elsewhere: chats.data ? elsewhere.filter(item => !item.waiting) : [], error: chats.error, retry: () => void chats.refetch(),
  }
}
