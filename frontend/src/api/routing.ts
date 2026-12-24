import { http, segment } from './http'

export type Rule = {
  task: string; allowed: string[]; pinned: string | null; allow_unqualified: boolean
  max_usd: string | null; require_local: boolean
}
type Model = {
  key: string; model: string; provider: string; enabled: boolean; locality_label: string; priced_today: boolean
  context_tokens: number; max_output_tokens: number; capabilities: string[]
}
export type Catalog = {
  routing_enabled: boolean; routed_tasks: string[]; revision: number; models: Model[]; ask: Rule | null; note: string
}
export type Policy = { catalog_changed: boolean; revision: number; inactive_tasks: string[]; rules: Rule[] }
type Policies = { active: Policy | null; shadow: Policy | null; note: string }
export type Preview = { task: string; input_tokens_upper: number; max_output_tokens: number; disclosure: string; needs: string[] }
type Candidate = {
  key: string; eligible: boolean; reasons: string[]; qualification: string; locality: string; ceiling_usd: string | null
}
type Decision = { selected: string | null; candidates: Candidate[]; reason: string; note: string }
type Usage = { outcome: string; input_tokens: number | null; output_tokens: number | null; actual_usd: string | null }
type RecordRow = {
  id: string; task: string; created_at: string | null; shadow_of: string | null; selected: string | null
  reason: string; qualification: string | null; ceiling_usd: string | null; usage: Usage[]
}

const base = (project: string) => '/projects/' + segment(project) + '/routing'
export const catalog = (signal: AbortSignal) => http.get<Catalog>('/models/catalog', { signal })
export const policy = (project: string, signal: AbortSignal) => http.get<Policies>(base(project) + '/policy', { signal })
export const explain = (project: string, request: Preview) => http.post<Decision>(base(project) + '/explain', request)
export const decisions = (project: string, offset: number, signal: AbortSignal) =>
  http.get<{ items: RecordRow[]; limit: number }>(base(project) + '/decisions', { signal, query: { offset, limit: 20 } })
