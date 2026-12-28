import type { Tier } from './architecture'
import { http, segment } from './http'

export type ImpactSelection = { snapshot_id: string; flow_run_id?: string }
export type ImpactOperation = {
  kind: 'require_parameter' | 'remove_parameter' | 'remove_return_field' | 'set_return_boolean' | 'set_integer_threshold'
    | 'rename_symbol' | 'remove_symbol' | 'remove_api_field' | 'require_api_field' | 'rename_api_field'
    | 'set_endpoint_path' | 'set_endpoint_method' | 'remove_database_column' | 'set_database_constraint' | 'set_configuration_default'
  target: string
  member?: string
  value?: boolean | number | string | null
  new_name?: string
  family?: 'query' | 'body' | 'response'
  constraint?: 'nullable' | 'unique' | 'primary_key'
}
export type ImpactInput =
  | { mode: 'entity'; before: ImpactSelection; entity: string }
  | { mode: 'snapshots'; before: ImpactSelection; after: ImpactSelection; locators: string[]; architecture_rule_version?: number }
  | { mode: 'hypothesis'; before: ImpactSelection; locators: string[]; operations: ImpactOperation[]; confirm: true }
  | { mode: 'patch'; before: ImpactSelection; patch: string }
export type ImpactChange = {
  id: string; entity?: string; field?: string; locator: string; property: string; comparison?: string
  before: unknown; after: unknown; old_line?: number | null; new_line?: number | null
}
export type ImpactStep = {
  key: string; source: string; target: string; relation: string; tier: Tier
  reached_label?: string | null; locator?: string | null; conditions?: string[]
}
/** One path from the change to the finding, or one place in a file. */
export type ImpactWitness = {
  side?: string; conditions?: string[]; steps?: ImpactStep[]
  line?: number | null; old_line?: number | null; new_line?: number | null; read_line?: number | null
  local?: { line?: number | null; locator?: string | null; [key: string]: unknown }
  [key: string]: unknown
}
export type ImpactFinding = {
  origin: string; entity: string; label?: string | null; locator?: string | null; mechanism: string; consequence: string
  distance: string; relationship_tier: Tier; side?: string; property?: string
  witnesses?: ImpactWitness[]; witness?: ImpactWitness; uncertainty?: string[]
  priority?: { level: string; reasons: string[] }
}
export type ImpactReport = {
  /** Whether this answer was also stored. A report read back does not say. */
  retained?: boolean
  contract: string
  mode?: string
  authority?: { old: { snapshot_id: string } | null; new: { snapshot_id: string } | null }
  status: string
  result_digest: string
  architecture_rules?: { version: number; digest: string; old_graph: string; new_graph: string }
  gaps: string[]
  changes: ImpactChange[]
  findings: ImpactFinding[]
  tests: { origin: string; test: string; locator: string; property_assertions: unknown[]; matching_input?: number; condition_specific_execution: string }[]
  verification_gaps: { origin: string; property: string; locator: string; reason: string }[]
  frontier: unknown[]
}
export type SavedImpact = { result_digest: string; created_at: string; mode: string; status: string }
export type Interpretation = {
  candidate: ImpactOperation | null
  targets: { key: string; locator: string; line: number | null }[]
  unknowns: string[]
}
export type Coverage = {
  sides: Record<string, { inventory: string; declarations: string; relationship_exposure: string; supplemental_properties: string; properties: Record<string, string> }>
  supplemental_comparison: string | null
  property_comparison: Record<string, string>
}
export type Preparation = {
  status: string
  completed: { locator: string; id: string; reused: boolean }[]
  gaps: { locator: string; reason: string }[]
  seal: { id: string; reused: boolean } | null
}
export type ImpactVerification = {
  status: string
  reasons: string[]
  integrity: string
  freshness: string
  compatibility: string
  evidence_verification: string
  analysis_completeness: string
}

const base = (project: string) => `/projects/${segment(project)}/impact`

export const analyzeImpact = (project: string, input: ImpactInput, save: boolean, signal?: AbortSignal) =>
  http.post<ImpactReport>(`${base(project)}/analyses`, { ...input, save }, { signal })
export const prepareImpact = (project: string, selection: ImpactSelection, locators: string[], sealFlow: boolean, signal?: AbortSignal) =>
  http.post<Preparation>(`${base(project)}/preparations`, { selection, locators, seal_flow: sealFlow }, { signal })
/** A fixed grammar reads the sentence. No model is asked. */
export const interpretImpact = (project: string, selection: ImpactSelection, proposal: string, signal?: AbortSignal) =>
  http.post<Interpretation>(`${base(project)}/proposals/interpret`, { selection, text: proposal }, { signal })
/** The server skips the save when no time is left for it. */
export async function keepImpact(project: string, input: ImpactInput, signal?: AbortSignal): Promise<{ report: ImpactReport; kept: boolean }> {
  const report = await analyzeImpact(project, input, true, signal)
  return { report, kept: report.retained !== false }
}
/** The newest fifty saved reports of the project. */
export const listImpacts = (project: string, signal?: AbortSignal) =>
  http.get<{ items: SavedImpact[] }>(`${base(project)}/analyses`, { signal })
export const loadImpact = (project: string, id: string, signal?: AbortSignal) =>
  http.get<ImpactReport>(`${base(project)}/analyses/${segment(id)}`, { signal })
export const verifyImpact = (project: string, id: string, signal?: AbortSignal) =>
  http.get<ImpactVerification>(`${base(project)}/analyses/${segment(id)}`, { signal, query: { verify: true } })
export const impactCoverage = (project: string, selection: ImpactSelection, locator: string | undefined, after: string, signal?: AbortSignal) =>
  http.get<Coverage>(`${base(project)}/preparations/${segment(selection.snapshot_id)}`,
    { signal, query: { locator, after_snapshot_id: after || undefined, flow_run_id: selection.flow_run_id } })
