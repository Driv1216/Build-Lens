/** Durable workflows over an investigation or a verification session. */
import { http, segment } from './http'
import type { OperatorSession } from './build'

export type WorkflowStatus = 'ready' | 'running' | 'paused' | 'complete' | 'cancelled' | 'recovery_required' | 'unavailable'
export type WorkflowDefinition = 'investigation' | 'verification_repair'
export type Workflow = {
  id: string; project: string; generation: number; status: WorkflowStatus; phase: string
  pending_ref: string; cursor: number; version: string
  spec: {
    definition: WorkflowDefinition; native_run: string; revision: string; verification: string | null
    exploration?: Record<string, unknown> | null
    repair?: { max_rounds: number; paths: string[]; diagnostic_jobs: string[] } | null
  }
}
/** The native decision the workflow waits for. `review` echoes the text this digest covers. */
export type WorkflowDecision = { kind: string; body: unknown; confirmation: string; review_required: boolean; review: string }
export type WorkflowEvent = { cursor: number; payload: Record<string, unknown> }

const base = (project: string) => `/projects/${segment(project)}/runtime/workflows`

export const listWorkflows = (project: string, signal?: AbortSignal) => http.get<Workflow[]>(base(project), { signal })
export const getWorkflow = (project: string, id: string, signal?: AbortSignal) => http.get<Workflow>(`${base(project)}/${segment(id)}`, { signal })
export const getWorkflowDecision = (project: string, id: string, signal?: AbortSignal) => http.get<WorkflowDecision>(`${base(project)}/${segment(id)}/preview`, { signal })
export const getWorkflowEvents = (project: string, id: string, signal?: AbortSignal) => http.get<WorkflowEvent[]>(`${base(project)}/${segment(id)}/events`, { signal, query: { after: 0 } })

const post = <T>(session: OperatorSession, path: string, generation: number, body: Record<string, unknown> = {}) =>
  http.post<T>(`${base(session.project)}${path}`, { generation, request: crypto.randomUUID(), ...body }, { csrf: session.csrf })

export const createWorkflow = (session: OperatorSession, spec: Record<string, unknown>) => post<Workflow>(session, '', 0, { spec })
export const stepWorkflow = (session: OperatorSession, item: Workflow, action: 'advance' | 'recover' | 'cancel') =>
  post<Workflow>(session, `/${segment(item.id)}/${action}`, item.generation)
export const reviewWorkflowDecision = (session: OperatorSession, item: Workflow, review: string) =>
  post<WorkflowDecision>(session, `/${segment(item.id)}/preview`, item.generation, { review })
/** Records the decision for this exact digest, then continues with it. */
export async function decideWorkflow(session: OperatorSession, item: Workflow, decision: Pick<WorkflowDecision, 'confirmation' | 'review'>): Promise<Workflow> {
  const { id } = await post<{ id: string }>(session, `/${segment(item.id)}/decisions`, item.generation, { confirmation: decision.confirmation, review: decision.review })
  return post<Workflow>(session, `/${segment(item.id)}/resume`, item.generation, { decision: id })
}
