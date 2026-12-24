import type { Tier } from './architecture'
import { http, segment } from './http'

export interface Question { id: string; text: string; disposition: 'open' | 'resolved' | 'bounded' | 'unresolved'; evidence: string[]; limits: string[] }
export interface Interpretation { attributed_to: string; text: string; premises: string[]; counterevidence: string[]; alternatives: string[]; status: string }
export interface Hypothesis { id: string; prediction: string; refuter_or_gap: string; mechanical: { rule: string; outcome: string; proposition: { subject: string; property: string; condition: string[] }; witnesses: string[]; limits: string[] }[]; interpretation: Interpretation }
export interface Evidence { id: string; receipt: string; snapshot: string; tool: string; handle: { kind: string; key: string; locator: string | null; line: number | null; replay: string; digest?: string | null; observation?: string | null }; captured: InvestigationCapture | null; limits: string[] }
/** What was kept of one result. Which fields exist depends on the tool. */
export interface InvestigationCapture { text?: string; start_line?: number; end_line?: number; capture_limit?: string; limit?: string; tier?: Tier; report_digest?: string; [key: string]: unknown }
export interface InvestigationIntent { question: string; snapshot_id: string; baseline_id?: string | null; locators: string[]; identifiers: string[]; profile: 'local' | 'standard' | 'deeper'; model_opt_in: boolean; flow_keys?: string[]; architecture_keys?: string[] }
export interface Investigation { runtime_proposals?: Record<string, unknown>[]; runtime_execution?: string | null; id: string; checkpoint: number; status: 'running' | 'paused' | 'awaiting_approval' | 'completed' | 'cancelled' | 'stale'; intent: InvestigationIntent; effective_profile: { name: string; native_attempts: number; model_attempts: number; active_ms: number; rows: number; graph_pages: number }; usage: Record<string, number>; questions: Question[]; hypotheses: Hypothesis[]; evidence: Evidence[]; limits: string[]; pending: { digest: string } | null; report: { integrity_digest: string; stop_reason: string; next_check: string; surviving_alternatives: string[] } | null }
export interface ExactPreview { digest: string; provider: string; model: string; destination: string; canonical: string; expires_at: number; checkpoint: number }
export interface History { id: string; question: string; status: string; checkpoint: number }
export interface EvidenceReplay { evidence_verification: string; evidence_availability: string; capture_integrity: string; reason: string; dependent_findings: string }
export interface ReportInspection { integrity: string; freshness: string; evidence_verification: string; evidence_availability: string; contract_compatibility: string }

const root = (project: string) => `/projects/${segment(project)}/investigations`
const run = (project: string, id: string) => `${root(project)}/${segment(id)}`
const at = (state: Investigation) => ({ expected_checkpoint: state.checkpoint, request_id: crypto.randomUUID() })

export const getInvestigation = (project: string, id: string, signal?: AbortSignal) => http.get<Investigation>(run(project, id), { signal })
/** The newest thirty. */
export const investigationHistory = (project: string, signal?: AbortSignal) => http.get<History[]>(root(project), { signal })
/** Repeating the same `requestId` returns the investigation that was started the first time. */
export const startInvestigation = (project: string, intent: InvestigationIntent, requestId: string) =>
  http.post<Investigation>(root(project), { intent, request_id: requestId })
/** One bounded piece of work. Aborting it stops the work on the server too. */
export const advanceInvestigation = (project: string, state: Investigation, signal?: AbortSignal) =>
  http.post<Investigation>(`${run(project, state.id)}/slice`, { ...at(state), manual: false }, { signal })
export const controlInvestigation = (project: string, state: Investigation, command: 'pause' | 'resume' | 'cancel' | 'skip') =>
  http.post<Investigation>(`${run(project, state.id)}/${command}`, at(state))
/** Sends the previewed request once, and only while its digest still matches. */
export const approveInvestigation = (project: string, state: Investigation, digest: string) =>
  http.post<Investigation>(`${run(project, state.id)}/approve`, { ...at(state), digest })
export const previewInvestigation = (project: string, id: string, signal?: AbortSignal) => http.get<ExactPreview>(`${run(project, id)}/preview`, { signal })
export const replayInvestigationEvidence = (project: string, id: string, reference: string) =>
  http.get<EvidenceReplay>(`${run(project, id)}/evidence/${segment(reference)}`)
export const handoffInvestigation = (project: string, state: Investigation, selected: string[]) =>
  http.post<{ id: string }>(`${run(project, state.id)}/handoff`, { ...at(state), selected_findings: selected })
export const inspectInvestigationReport = (project: string, id: string, signal?: AbortSignal) => http.get<ReportInspection>(`${run(project, id)}/report`, { signal })
