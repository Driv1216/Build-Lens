import { http, segment, send } from './http'

export type Family = 'interface' | 'api' | 'database' | 'architecture' | 'security' | 'other'
export type Requirement = { id: string; text: string; hard: boolean; family: Family; origin?: string }
export type Intent = {
  snapshot_id: string
  objective: string
  requirements: Requirement[]
  constraints: Requirement[]
  locators: string[]
  symbols: string[]
}
export type Assertion = {
  id: string; text: string; classification: 'known' | 'inferred' | 'unknown'
  origin: string; evidence: string[]
}
export type Evidence = {
  id: string; kind: string; key: string; digest: string | null; locator: string | null
  line: number | null; replay: string; tool: string; receipt: string
  authority: Record<string, unknown>; observation?: string | null
}
export type Obligation = {
  id: string; origin: string; family: Family; target: string; property: string
  setup: string; assertion: string; critical: boolean; status: string; reason: string
  strategy: string | null; change: string | null; requirement: string | null
  evidence: string[]; test_signals: Record<string, unknown>[]
  consequences?: string[]
}
export type Task = {
  id: string; title: string; phase: string; changes: string[]; requirements: string[]
  prerequisites: { task: string; kind: string; reason: string }[]
  requires: Record<string, unknown>[]; effects: Record<string, unknown>[]
  verification?: { obligation: string; target: string; property: string; scope: string; input: string; expected: string }[]
}
export type Strategy = {
  id: string; title: string; rationale: string; tradeoffs: string[]; tasks: Task[]
  changes: { id: string; description: string; target: string; evidence: string[] }[]
  risks: { title: string; consequence: string; severity: string; uncertainty: string; evidence: string[] }[]
  decisions: { id: string; question: string; consequence: string; evidence: string[] }[]
}
export type Draft = {
  recommended: string | null; strategies: Strategy[]; assumptions: string[]
  decisions: Strategy['decisions']
}
export type Check = { code: string; status: string; strategy?: string | null; subjects: string[]; evidence: string[] }
export type Analysis = {
  tool: string; receipt: string; mode?: string; report_digest?: string; gaps: string[]
  evidence_ids: string[]; changes?: Record<string, unknown>[]; findings?: Record<string, unknown>[]
  rules?: Record<string, unknown>[]; relationships?: Record<string, unknown>[]
  facts?: Record<string, unknown>[]; authority?: Record<string, unknown>
}
export type ProviderCall = { attempt: string; provider: string; model: string; status: string; returned_model?: string | null }
export type PlanContent = {
  intent: Intent; evidence: Evidence[]; draft: Draft; assertions: Assertion[]
  order: Record<string, string[]>; checks: Check[]; obligations: Obligation[]; gaps: string[]
  analysis: Analysis[]; receipts: string[]
  provider_activity?: ProviderCall[]
  assessments?: { strategy: string; status: string; violations: string[]; unknowns: string[] }[]
}
export type Candidate = {
  id: string; strategy: string; locator: string; operations: Record<string, unknown>[]
  baseline: Record<string, unknown>; digest: string; status: string; result: string | null
  reason: string | null
}
export type PlanState = PlanContent & {
  id: string; status: string; active: boolean; parent: string | null; provider_enabled: boolean
  candidates: Candidate[]
  provider_activity: ProviderCall[]
}
export type Revision = PlanContent & {
  id: string; completeness: string; analytical_validity: string; contract: string
}
export type Retained = {
  revision: Revision; digest: string; approval: string; freshness: string
  integrity: string; evidence_verification: string; changed_authority: string[]
  verification_gaps?: string[]
}
/** A revision with an image answers only to the paired browser. */
export type Withheld = { id: string; digest: string; access: 'operator_required' }
export type Preview = { digest: string; provider: string; model: string; destination: string; canonical: string; expires_at?: number }
export type Receipt = {
  invocation_id: string; name: string; outcome: string; code: string | null
  elapsed_ms: number; gaps: string[]; authority: Record<string, unknown>
}
export type PlanSummary = { id: string; objective: string; snapshot_id: string; status: string; parent: string | null }
export type RevisionSummary = { id: string; digest: string; snapshot_id: string; created_at: string }

const base = (project: string) => `/projects/${segment(project)}/plans`
const path = (project: string, plan: string) => `${base(project)}/${segment(plan)}`
const tools = (project: string, snapshot: string) => `/projects/${segment(project)}/snapshots/${segment(snapshot)}/tools`

export const getPlans = (project: string, signal?: AbortSignal) => http.get<PlanSummary[]>(base(project), { signal })
/** Repeating the same `requestId` returns the plan that was made the first time. */
export const createPlan = (project: string, intent: Intent, requestId: string) =>
  http.post<PlanState>(base(project), { intent, request_id: requestId })
export const revisePlan = (project: string, plan: string, parent: string, intent: Intent, requestId: string) =>
  http.post<PlanState>(`${path(project, plan)}/revise`, { intent, parent, request_id: requestId })
export const getPlan = (project: string, plan: string, signal?: AbortSignal) => http.get<PlanState>(path(project, plan), { signal })
export const getPlanHistory = (project: string, plan: string, signal?: AbortSignal) =>
  http.get<RevisionSummary[]>(`${path(project, plan)}/revisions`, { signal })
export const getRevision = (project: string, plan: string, revision: string, signal?: AbortSignal) =>
  http.get<Retained | Withheld>(`${path(project, plan)}/revisions/${segment(revision)}`, { signal })
export const verifyRevision = (project: string, plan: string, revision: string) =>
  http.get<Retained>(`${path(project, plan)}/revisions/${segment(revision)}/verification`)
export const exportRevision = async (project: string, plan: string, revision: string) =>
  (await send(`${path(project, plan)}/revisions/${segment(revision)}/export`)).blob()
export const planAction = <T>(project: string, plan: string, action: string, data: object, signal?: AbortSignal) =>
  http.post<T>(`${path(project, plan)}/${action}`, data, { signal })

export const getToolReceipt = (project: string, snapshot: string, id: string, signal?: AbortSignal) =>
  http.get<Receipt>(`${tools(project, snapshot)}/receipts/${segment(id)}`, { signal })
/** Reads the repository, compares the file with its fingerprint, and records the read. */
export async function readPlanFile(project: string, snapshot: string, locator: string, line: number): Promise<string> {
  const result = await http.post<{ data: { text: string } | null; receipt: Receipt }>(`${tools(project, snapshot)}/invoke`,
    { tool: 'read_file', arguments: { locator, start_line: line, lines: 30 } })
  if (!result.data) throw new Error(result.receipt.code ?? 'The source is not available.')
  return result.data.text
}
