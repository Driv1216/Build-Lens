/** Background jobs and the readiness ledger. Shapes follow docs/BACKGROUND_JOBS.md. */
import { http, segment } from './http'

export type PipelineStageId = 'snapshot' | 'structure' | 'processing' | 'embeddings' | 'catalog' | 'architecture' | 'flow_evidence' | 'flow'
export type JobState = 'blocked' | 'ready' | 'running' | 'succeeded' | 'dead' | 'cancelled' | 'dependency_failed'
export type WaitingReason = 'dependencies' | 'backoff' | 'no_worker' | 'capacity' | 'queued'

export type LedgerStage = {
  stage: PipelineStageId
  optional: boolean
  state: 'fresh' | 'stale' | 'missing' | 'blocked'
  run_id: string | null
  outcome: 'complete' | 'partial' | 'failed' | null
  completed_at: string | null
  reasons: string[]
  gaps: Record<string, number>
  requires: PipelineStageId[]
  waiting_on: PipelineStageId[]
  job: { id: string; state: JobState; waiting_reason: WaitingReason | null } | null
}
export type SnapshotSummary = {
  id: string; sequence: number; scan_completed_at: string; scan_status: 'complete' | 'partial'
  branch: string | null; head_commit: string | null; dirty: boolean | null
}
/** Reads the database only: it cannot say whether files changed since the snapshot. */
export type Ledger = {
  contract: string; project_id: string; snapshot: SnapshotSummary | null
  ready: boolean; next_stage: PipelineStageId | null; stages: LedgerStage[]
  jobs_enabled: boolean; active_group: string | null
}
export type PipelinePlan = {
  contract: string; project_id: string; snapshot_id: string | null
  snapshot: 'new' | 'keep'; include_embeddings: boolean; digest: string; executable: boolean; runs: number
  stages: { stage: PipelineStageId; action: 'run' | 'skip' | 'blocked'; state: string; reasons: string[]; run_id: string | null }[]
  repository: null | {
    unchanged: boolean; reasons: string[]; added: number; changed: number; removed: number
    uncompared: number; git_changed: boolean
  }
}
export type Job = {
  project_id: string; id: string; group: string | null; kind: string; job_class: string
  state: JobState; waiting_reason: WaitingReason | null
  fingerprint: string; attempt: number; max_attempts: number; cancel_requested: boolean
  result: null | { outcome: 'completed' | 'already_current'; run_outcome: string | null; gaps: Record<string, number> }
  error_code: string | null
  created_at: string; started_at: string | null; finished_at: string | null
}
export type Workers = {
  workers: { id: string; classes: string[]; live: boolean; draining: boolean }[]
  classes: { name: string; capacity: number; running: number; ready: number; live_workers: number }[]
}

const base = (project: string) => `/projects/${segment(project)}`

export const getLedger = (project: string, signal?: AbortSignal) => http.get<Ledger>(`${base(project)}/pipeline`, { signal })
/** `auto` reads the repository to decide whether a new snapshot is needed. Nothing is stored. */
export const planPipeline = (project: string, options: { snapshot: 'auto' | 'new' | 'keep'; include_embeddings: boolean }) =>
  http.post<PipelinePlan>(`${base(project)}/pipeline/plan`, options)
/** Repeating the same `request` returns the same jobs, so a lost response can be retried safely. */
export const runPipeline = (project: string, request: string, plan: PipelinePlan) =>
  http.post<{ group: string; jobs: Job[] }>(`${base(project)}/jobs/pipeline`, {
    request, digest: plan.digest, snapshot: plan.snapshot, include_embeddings: plan.include_embeddings,
  })
export const listJobs = (project: string, signal?: AbortSignal) =>
  http.get<{ items: Job[]; next_cursor: string | null }>(`${base(project)}/jobs`, { signal, query: { limit: 50 } })
export const cancelJob = (project: string, job: Job) =>
  http.post<Job>(`${base(project)}/jobs/${segment(job.id)}/cancel`, { request: crypto.randomUUID() })
export const retryJob = (project: string, job: Job) =>
  http.post<Job>(`${base(project)}/jobs/${segment(job.id)}/retry`, { request: crypto.randomUUID(), fingerprint: job.fingerprint })
export const getWorkers = (signal?: AbortSignal) => http.get<Workers>('/workers', { signal })
export const listSnapshots = (project: string, cursor: string | null, signal?: AbortSignal) =>
  http.get<{ items: SnapshotSummary[]; next_cursor: string | null }>(`${base(project)}/snapshots`, { signal, query: { cursor, limit: 20 } })

export const unfinished = (job: Pick<Job, 'state'>) => job.state === 'blocked' || job.state === 'ready' || job.state === 'running'
