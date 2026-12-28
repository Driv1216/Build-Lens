import type { QueryClient } from '@tanstack/react-query'
import { askBuildLens, type AskResponse } from '../api/ask'
import { getChat, type Chat, type Kind, type Options, type Turn } from '../api/chats'
import { getEmbeddings, getReranker } from '../api/embeddings'
import { interpretImpact, keepImpact, type ImpactInput } from '../api/impact'
import { startInvestigation } from '../api/investigations'
import { keys } from '../api/keys'
import { createPlan, planAction } from '../api/planning'
import { listEntities, type Entity } from '../api/semantic'
import { runKey, runsKey } from '../components/investigate/runKeys'
import { isPatch, patchOf } from './route'

export type Started = { record?: string; detail?: AskResponse }
type Scope = { client: QueryClient; project: string; signal: AbortSignal }
const QUESTION_LIMIT = 4096

/** Which of the written paths are files of this snapshot. The others are left out, not guessed at. */
export async function known(project: string, snapshot: string, paths: string[], signal: AbortSignal): Promise<string[]> {
  const found = await Promise.all(paths.map(async path => {
    const page = await listEntities(project, snapshot, { q: path, kind: 'file' }, 0, signal).catch(() => null)
    const files = page?.items.filter(item => item.locator === path || item.locator.endsWith(`/${path}`)) ?? []
    return files.find(item => item.locator === path)?.locator ?? (files.length === 1 ? files[0].locator : null)
  }))
  return [...new Set(found.filter(item => item !== null))]
}

/** The declarations with exactly the names the message uses. */
export async function declared(project: string, snapshot: string, options: Pick<Options, 'locators' | 'names'>, signal?: AbortSignal): Promise<Entity[]> {
  const pages = await Promise.all([
    ...options.names.map(async name => (await listEntities(project, snapshot, { q: name }, 0, signal)).items.filter(item => item.name === name && item.kind !== 'file')),
    ...options.locators.map(async path => (await listEntities(project, snapshot, { q: path, kind: 'file' }, 0, signal)).items.filter(item => item.locator === path)),
  ])
  return [...new Map(pages.flat().map(item => [item.entity_key, item])).values()]
}

export const reportKey = (project: string, report: string) => ['project', project, 'impact-report', report] as const
/** A report that the server could not store. It is shown until this tab reloads. */
export const looseReportKey = (project: string, turn: string) => ['project', project, 'impact-loose', turn] as const

export async function reportFor(client: QueryClient, project: string, turn: string, input: ImpactInput, signal?: AbortSignal): Promise<Started> {
  const { report, kept } = await keepImpact(project, input, signal)
  client.setQueryData(kept ? reportKey(project, report.result_digest) : looseReportKey(project, turn), report)
  return kept ? { record: report.result_digest } : {}
}

/** What each kind of message starts. All of it runs on the local server. */
export const START: Record<Kind, (scope: Scope, turn: Turn, options: Options) => Promise<Started>> = {
  async ask({ client, project, signal }, turn, { snapshot, locators }) {
    const [embeddings, reranker] = await Promise.all([
      client.fetchQuery({ queryKey: keys.stage(project, snapshot, 'embeddings'), queryFn: () => getEmbeddings(project, snapshot, signal) }),
      client.fetchQuery({ queryKey: ['reranker'], queryFn: () => getReranker(signal) }),
    ])
    const answer = await askBuildLens(project, snapshot, turn.message, embeddings.search_available ? 'hybrid' : 'lexical',
      reranker.available ? 'local_cross_encoder' : 'retrieval_order', locators.length === 1 ? { locator_prefix: locators[0] } : {}, signal)
    return { detail: answer }
  },
  // The turn is the request: starting it again gives the same investigation or plan back.
  async investigation({ client, project }, turn, { snapshot, locators, names, profile }) {
    const state = await startInvestigation(project, { question: turn.message.slice(0, QUESTION_LIMIT), snapshot_id: snapshot, baseline_id: null,
      locators, identifiers: names, profile, model_opt_in: profile !== 'local' }, turn.id)
    client.setQueryData(runKey(project, state.id), state)
    void client.invalidateQueries({ queryKey: runsKey(project), exact: true })
    return { record: state.id }
  },
  async plan({ client, project, signal }, turn, { snapshot, locators, names }) {
    const plan = await createPlan(project, { snapshot_id: snapshot, objective: turn.message.slice(0, QUESTION_LIMIT), requirements: [], constraints: [], locators, symbols: names }, turn.id)
    // Collecting evidence reads the snapshot and changes nothing. If it fails, the plan itself offers it again.
    if (plan.status === 'new') await planAction(project, plan.id, 'prepare', {}, signal).catch(() => null)
    void client.invalidateQueries({ queryKey: keys.plans(project) })
    return { record: plan.id }
  },
  async impact({ client, project, signal }, turn, options) {
    const run = (input: ImpactInput) => reportFor(client, project, turn.id, input, signal)
    const before = { snapshot_id: options.snapshot }
    if (isPatch(turn.message)) return run({ mode: 'patch', before, patch: patchOf(turn.message) })
    // A sentence that describes one exact change is shown as it was read, and waits for a yes.
    const reading = await interpretImpact(project, before, turn.message.slice(0, 2048), signal).catch(() => null)
    if (reading?.candidate) return {}
    const [entity, ...others] = await declared(project, options.snapshot, options, signal)
    if (!entity || others.length) return {}
    return run({ mode: 'entity', before, entity: entity.entity_key })
  },
  build: async () => ({}),
  review: async () => ({}),
}

/** A conversation from the server, unless this tab has more of it. */
export async function readChat(client: QueryClient, project: string, chat: string, signal: AbortSignal): Promise<Chat> {
  const held = client.getQueryData<Chat>(keys.chat(project, chat))
  try {
    const stored = await getChat(project, chat, signal)
    return held && held.turns.length > stored.turns.length ? held : stored
  } catch (error) {
    if (held) return held
    throw error
  }
}
