/** Builds, their verification and their application to the checkout. Shapes follow `domain/build_*.py`. */
import { http, segment, send, type Query } from './http'

export type OperatorSession = { project: string; csrf: string; expires_in_seconds: number }
export type Cursor<T> = { items: T[]; cursor: string | null }

export type BuildStatus =
  | 'approval_required' | 'ready' | 'editing' | 'ready_for_verification' | 'cancelled'
  | 'recovery_required' | 'executing' | 'applied'
export type BuildSummary = { id: string; plan: string; revision: string; generation: number; status: BuildStatus; created_at: string }
export type BuildTask = {
  id: string; prerequisites: string[]; status: string; checkpoint: string | null
  /** Why the task needed no edit. A claim: verification must still show it. */
  no_change?: { rationale: string; evidence: string[] }
}
export type WorkBudget = Record<string, number>
export type BuildBudget = { profile: string; work: WorkBudget; vm: { vcpus: number; memory_mib: number; writable_disk_mib: number } }
export type WriteScope = { paths: string[]; directories: string[]; protected: string[]; effects: string[]; unprotected?: string[] }
export type BuildGrant = {
  project: string; run: string; plan: string; revision: string; revision_digest: string
  approval?: string; approval_generation?: number; strategy: string; baseline: string
  scope: WriteScope; budget: BuildBudget
}
export type ModelRoute = {
  decision?: string; task?: string; key?: string; provider?: string; model?: string; locality?: string
  qualification?: string; reason?: string; ceiling_usd?: string | number | null
}
export type PendingRequest = {
  route?: ModelRoute | null
  request_digest: string; provider: string; model: string; expires: number
  token_reservation: number; body: Record<string, unknown>; settings: Record<string, unknown>
}
export type BuildRun = {
  generation: number; status: BuildStatus; checkpoint: string; checkpoints: string[]
  active_task: string | null; pending_request: string | null; tasks: BuildTask[]
  used: Record<string, number>
  agent: null | {
    phase: string; stop_reason: string | null; steps: number
    pending: null | PendingRequest
    decision: null | { rationale: string; action: { kind?: string } & Record<string, unknown> }
    observations: { checkpoint: string; kind: string; payload: Record<string, unknown>; outcome?: string }[]
  }
  grant: BuildGrant
  /** Present once the Build has been applied to the checkout. */
  application?: { execution: string; verification: string; checkpoint: string; proposal: string; status: string }
}
export type BuildObligation = {
  id: string; origin?: string; property_class?: string; property: string; target: string; setup: string; expected: string
  mandatory: boolean; critical: boolean; required_tier: number; outcome: string; source_requirement?: string | null
}
export type ObligationView = { generation: number; checkpoint: string; obligations: BuildObligation[] }
/** `digest` names the exact run state; `grantDigest` names the authority an owner approves. */
export type RunView = { state: BuildRun; digest: string; grantDigest: string }
export type NextAction = { action: string; path: string; reason: string }
export type NextActions = { generation: number; status: string; confirmation: string; actions: NextAction[] }
export type BuildEvent = { generation: number; request_id: string; action: string; command_digest: string; state_digest: string; created_at: string }

export type ReportStatus = 'verified' | 'partially_verified' | 'failed' | 'partial' | 'unverified'
export type EvidenceOrigin = 'fail_to_pass' | 'new_target' | 'preserved_only'
export type VerificationReport = {
  /** Absent or `build-verification.v1` on older reports, which record no origin and no regression. */
  version?: string
  status: ReportStatus
  scope?: { material_impact_resolved?: boolean }
  obligations?: { obligation: string; mandatory: boolean; required_tier: number; outcome: string; receipts: string[]; reason: string; evidence_origin?: EvidenceOrigin | null }[]
  requirements?: { requirement: string; origin: EvidenceOrigin | null }[]
  regression?: null | {
    status: 'executed' | 'regression_not_executed'; reason: 'no_policy' | 'environment_incompatible' | 'incomplete' | null
    executed: string[]; not_executed: string[]
  }
}
export type VerificationCheck = { id: string; obligation: BuildObligation; assertion: string; evidence_kind: string; required: boolean; parameters?: Record<string, unknown> }
export type VerificationReceipt = { id: string; check: string; outcome: string; termination: string; evidence_kind: string; classification?: string }
export type VerificationSession = {
  id: string; generation: number; build_generation: number
  status: 'approval_required' | 'approved' | 'running' | 'complete' | 'cancelled'
  scope: { checkpoint: string; environment: string; material_impact_resolved: boolean }
  obligations: BuildObligation[]; checks: VerificationCheck[]; receipts: VerificationReceipt[]
  pending_check?: string | null; pending_batch?: { id: string; shards: unknown[] } | null
  report: VerificationReport | null
}
export type VerificationView = { state: VerificationSession; confirmation: string; recovery_confirmation?: string }
export type VerificationSummary = { id: string; checkpoint: string; generation: number; status: VerificationSession['status']; report_status: ReportStatus | null; created_at: string }

export type ApplicationRow = { path: string; effect: string }
export type Blocker = { code: string; session?: string; receipt?: string; obligation?: string; explanation?: string }
export type ApplicationPreview = {
  /** Null while a blocker stands: there is nothing to confirm yet. */
  confirmation: string | null
  blockers: Blocker[]
  proposal: {
    generation: number; checkpoint: string; root: string; rows: ApplicationRow[]; directories?: string[]; assumption: string
    evidence?: {
      status: ReportStatus; preserved_only?: string[]; regression?: VerificationReport['regression']
      sessions?: { id: string; status: string; report: ReportStatus | null }[]
      contradictions?: { session: string; receipt: string; obligation: string; explanation: string }[]
    }
  }
}
export type Answers = { explanations: Record<string, string>; accept_partially_verified: boolean }
export type RecoveryAction = 'complete' | 'restore'
export type Journal = {
  status: 'preparing' | 'accepted' | 'applied_under_quiescence' | 'recovery_required' | 'restored'
  reason?: string; retained_versions: string
  proposal: { rows: ApplicationRow[]; assumption: string; checkpoint: string }
  steps: { path?: string; established?: boolean; done?: boolean }[]
  recoveries?: { execution: string; action: RecoveryAction; status: string; skipped: Skipped[]; resolved: boolean }[]
  /** Only on the answer to a write: whether the Build itself was closed. */
  build?: { status: string; code?: string }
}
export type Skipped = { path: string; reason: string }
export type RecoveryProposal = {
  confirmation: string
  proposal: { action: RecoveryAction; rows: ApplicationRow[]; skipped: Skipped[]; directories: string[]; remove_directories: { path: string }[]; assumption: string }
}

export const currentSession = (signal?: AbortSignal) => http.get<OperatorSession>('/build-sessions/current', { signal })
export const activateSession = (code: string) => http.post<OperatorSession>('/build-sessions/activate', { code })
export async function revokeSession(csrf: string): Promise<void> {
  await http.post('/build-sessions/revoke', {}, { csrf })
}

const builds = (project: string) => `/projects/${segment(project)}/builds`
const base = (project: string, run: string) => `${builds(project)}/${segment(run)}`

/** Reads and writes below one Build. Writes take the CSRF token of the paired session. */
export const getBuildPart = <T>(project: string, run: string, path: string, signal?: AbortSignal, query?: Query) =>
  http.get<T>(`${base(project, run)}/${path}`, { signal, query })
export const postBuildPart = <T>(session: OperatorSession, run: string, path: string, body: unknown) =>
  http.post<T>(`${base(session.project, run)}/${path}`, body, { csrf: session.csrf })

export const listBuilds = (project: string, cursor: string | null, signal?: AbortSignal) =>
  http.get<Cursor<BuildSummary>>(builds(project), { signal, query: { cursor, limit: 20 } })

const unquoted = (value: string | null) => (value ?? '').replaceAll('"', '')
export async function getRun(project: string, run: string, signal?: AbortSignal): Promise<RunView> {
  const answer = await send(base(project, run), { signal })
  return { state: await answer.json(), digest: unquoted(answer.headers.get('ETag')), grantDigest: answer.headers.get('X-Build-Grant-Digest') ?? '' }
}

export type GrantRequest = { run: string; plan: string; revision: string; revision_digest: string; strategy: string; scope: WriteScope; budget?: BuildBudget }
/** Reads the repository again to name the exact baseline. Nothing is stored. */
export async function previewBuild(session: OperatorSession, body: GrantRequest): Promise<{ grant: BuildGrant; digest: string }> {
  const answer = await send(`${builds(session.project)}/preview`, {
    method: 'POST', body: JSON.stringify(body), headers: { 'X-Build-CSRF': session.csrf },
  })
  return { grant: await answer.json(), digest: unquoted(answer.headers.get('ETag')) }
}
export const createBuild = (session: OperatorSession, grant: BuildGrant) =>
  http.post<BuildRun>(builds(session.project), grant, { csrf: session.csrf })

/** The digest the server computes for JSON values: sorted keys, no spaces, SHA-256. */
export async function canonicalDigest(value: unknown): Promise<string> {
  const sorted = (item: unknown): unknown => Array.isArray(item) ? item.map(sorted)
    : item && typeof item === 'object' ? Object.fromEntries(Object.entries(item).sort(([a], [b]) => (a < b ? -1 : 1)).map(([key, inner]) => [key, sorted(inner)]))
    : item
  const bytes = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(JSON.stringify(sorted(value))))
  return Array.from(new Uint8Array(bytes), byte => byte.toString(16).padStart(2, '0')).join('')
}
