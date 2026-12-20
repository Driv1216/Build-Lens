import { request, requestResponse } from './client'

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
export type Check = { code: string; status: string; subjects: string[]; evidence: string[] }
export type Analysis = {
  tool: string; receipt: string; mode?: string; report_digest?: string; gaps: string[]
  evidence_ids: string[]; changes?: Record<string, unknown>[]; findings?: Record<string, unknown>[]
  rules?: Record<string, unknown>[]; relationships?: Record<string, unknown>[]
  facts?: Record<string, unknown>[]; authority?: Record<string, unknown>
}
export type PlanContent = {
  intent: Intent; evidence: Evidence[]; draft: Draft; assertions: Assertion[]
  order: Record<string, string[]>; checks: Check[]; obligations: Obligation[]; gaps: string[]
  analysis: Analysis[]; receipts: string[]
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
  provider_activity: { attempt: string; provider: string; model: string; status: string }[]
}
export type Revision = PlanContent & {
  id: string; completeness: string; analytical_validity: string; contract: string
}
export type Retained = {
  revision: Revision; digest: string; approval: string; freshness: string
  integrity: string; evidence_verification: string; changed_authority: string[]
  verification_gaps?: string[]
}
export type Preview = { digest: string; provider: string; model: string; destination: string; canonical: string }
export type Receipt = {
  invocation_id: string; name: string; outcome: string; code: string | null
  elapsed_ms: number; gaps: string[]; authority: Record<string, unknown>
}
type PlanSummary = { id: string; objective: string; snapshot_id: string; status: string; parent: string | null }
type RevisionSummary = { id: string; digest: string; snapshot_id: string; created_at: string }

const base = (project: string) => `/projects/${project}/plans`
const path = (project: string, plan: string) => `${base(project)}/${plan}`

export function getPlans(project: string, signal: AbortSignal) {
  return request<PlanSummary[]>(base(project), { signal })
}
export function createPlan(project: string, intent: Intent, signal: AbortSignal) {
  return request<PlanState>(base(project), {
    method: 'POST', body: JSON.stringify({ intent, request_id: crypto.randomUUID() }), signal,
  })
}
export function getPlan(project: string, plan: string, signal: AbortSignal) {
  return request<PlanState>(path(project, plan), { signal })
}
export function getPlanHistory(project: string, plan: string, signal: AbortSignal) {
  return request<RevisionSummary[]>(`${path(project, plan)}/revisions`, { signal })
}
export function getRevision(project: string, plan: string, revision: string, signal: AbortSignal) {
  return request<Retained>(`${path(project, plan)}/revisions/${revision}`, { signal })
}
export async function exportRevision(project: string, plan: string, revision: string, signal: AbortSignal) {
  const response = await requestResponse(`${path(project, plan)}/revisions/${revision}/export`, { signal })
  return response.blob()
}
export function planAction<T>(
  project: string, plan: string, action: string, data: object, signal: AbortSignal,
) {
  return request<T>(`${path(project, plan)}/${action}`, {
    method: 'POST', body: JSON.stringify(data), signal,
  })
}
export function getToolReceipt(project: string, snapshot: string, id: string, signal: AbortSignal) {
  return request<Receipt>(`/projects/${project}/snapshots/${snapshot}/tools/receipts/${id}`, { signal })
}
export async function readPlanFile(
  project: string, snapshot: string, locator: string, line: number, signal: AbortSignal,
) {
  const result = await request<{ data: { text: string } | null; receipt: Receipt }>(
    `/projects/${project}/snapshots/${snapshot}/tools/invoke`,
    {
      method: 'POST', signal,
      body: JSON.stringify({ tool: 'read_file', arguments: { locator, start_line: line, lines: 30 } }),
    },
  )
  if (!result.data) throw new Error(result.receipt.code ?? 'Source is unavailable')
  return result.data.text
}

export function verifyRevision(project: string, plan: string, revision: string, signal: AbortSignal) {
  return request<Retained>(`${path(project, plan)}/revisions/${revision}/verification`, { signal })
}
