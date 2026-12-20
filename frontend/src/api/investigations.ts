import { request } from './client'

export interface Question { id: string; text: string; disposition: string; evidence: string[]; limits: string[] }
export interface Interpretation { attributed_to: string; text: string; premises: string[]; counterevidence: string[]; alternatives: string[]; status: string }
export interface Hypothesis { id: string; prediction: string; refuter_or_gap: string; mechanical: { rule: string; outcome: string; proposition: { subject: string; property: string; condition: string[] }; witnesses: string[]; limits: string[] }[]; interpretation: Interpretation }
export interface Evidence { id: string; receipt: string; snapshot: string; tool: string; handle: { kind: string; key: string; locator: string | null; line: number | null; replay: string }; captured: Record<string, unknown> | null; limits: string[] }
export interface InvestigationIntent { question: string; snapshot_id: string; baseline_id?: string | null; locators: string[]; identifiers: string[]; profile: 'local' | 'standard' | 'deeper'; model_opt_in: boolean; flow_keys?: string[]; architecture_keys?: string[] }
export interface Investigation { runtime_proposals?: Record<string, unknown>[]; runtime_execution?: string | null; id: string; checkpoint: number; status: 'running' | 'paused' | 'awaiting_approval' | 'completed' | 'cancelled' | 'stale'; intent: InvestigationIntent; effective_profile: { name: string; native_attempts: number; model_attempts: number; active_ms: number; rows: number; graph_pages: number }; usage: Record<string, number>; questions: Question[]; hypotheses: Hypothesis[]; evidence: Evidence[]; limits: string[]; pending: { digest: string } | null; report: { integrity_digest: string; stop_reason: string; next_check: string; surviving_alternatives: string[] } | null }
export interface ExactPreview { digest: string; provider: string; model: string; destination: string; canonical: string; expires_at: number; checkpoint: number }
export interface History { id: string; question: string; status: string; checkpoint: number }
const root = (project: string) => `/projects/${encodeURIComponent(project)}/investigations`
export const getInvestigation = (project: string, id: string, signal?: AbortSignal) => request<Investigation>(`${root(project)}/${encodeURIComponent(id)}`, { signal })
export const investigationHistory = (project: string, signal?: AbortSignal) => request<History[]>(root(project), { signal })
export const startInvestigation = (project: string, intent: InvestigationIntent, signal?: AbortSignal) => request<Investigation>(root(project), { method: 'POST', signal, body: JSON.stringify({ intent, request_id: crypto.randomUUID() }) })
export const advanceInvestigation = (project: string, state: Investigation, signal?: AbortSignal, manual = false) => request<Investigation>(`${root(project)}/${state.id}/slice`, { method: 'POST', signal, body: JSON.stringify({ expected_checkpoint: state.checkpoint, request_id: crypto.randomUUID(), manual }) })
export const controlInvestigation = (project: string, state: Investigation, command: string, signal?: AbortSignal, digest?: string) => request<Investigation>(`${root(project)}/${state.id}/${command}`, { method: 'POST', signal, body: JSON.stringify({ expected_checkpoint: state.checkpoint, request_id: crypto.randomUUID(), ...(digest ? { digest } : {}) }) })
export const previewInvestigation = (project: string, state: Investigation, signal?: AbortSignal) => request<ExactPreview>(`${root(project)}/${state.id}/preview`, { signal })

export const replayInvestigationEvidence = (project: string, id: string, reference: string) => request<Record<string, unknown>>(`${root(project)}/${id}/evidence/${encodeURIComponent(reference)}`)
export const handoffInvestigation = (project: string, state: Investigation, selected: string[]) => request<{ id: string }>(`${root(project)}/${state.id}/handoff`, { method: 'POST', body: JSON.stringify({ expected_checkpoint: state.checkpoint, request_id: crypto.randomUUID(), selected_findings: selected }) })

export interface ReportInspection { integrity: string; freshness: string; evidence_verification: string; evidence_availability: string; contract_compatibility: string }
export const inspectInvestigationReport = (project: string, id: string, signal?: AbortSignal) => request<ReportInspection>(`${root(project)}/${id}/report`, { signal })
