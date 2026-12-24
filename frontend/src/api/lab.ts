import { http, segment } from './http'

export type ParamSpec = {
  kind: 'int' | 'float' | 'bool' | 'choice' | 'int_list' | 'float_list'
  default: unknown
  minimum: number | null
  maximum: number | null
  choices: string[]
  help: string
}

export type PipelineCatalogEntry = {
  id: string
  family: 'native' | 'langchain' | 'llamaindex' | 'langchain_postgres'
  label: string
  outcome: string
  corpus_modes: string[]
  native_chunk_identity: boolean
  available: boolean
  reasons: string[]
  params: Record<string, ParamSpec>
}

export type LabStatus = {
  contract: string
  python: string
  extras: Record<string, Record<string, string | null>>
  extras_installed: Record<string, boolean>
  isolated_environments: Record<string, boolean>
  lab_database_configured: boolean
  generation: { enabled: boolean; state: string }
  models: Record<string, { available: boolean; contract?: string } | null>
  pipelines: PipelineCatalogEntry[]
}

/** A stored experiment. One that no longer fits the contract is listed with its error only. */
export type StoredExperiment = (ExperimentConfig & { valid: true; digest: string }) | { name: string; valid: false; error: string }

export type ExperimentConfig = {
  name: string
  pipeline: string
  corpus?: { mode?: string; include_unsupported?: boolean; filters?: Record<string, string | null> }
  embedding?: { source?: string }
  params?: Record<string, unknown>
  digest?: string
  contract?: string
}

export type LabSpan = { start_offset: number; end_offset: number } | null

export type LabItem = {
  ref: string
  rank: number
  text_sha256: string
  text_bytes: number
  locator: string | null
  artifact_fingerprint: string | null
  span: LabSpan
  anchored: boolean
  chunk_id: string | null
  score: number | null
  score_kind: string | null
  detail: Record<string, unknown>
}

export type LabStep = {
  seq: number
  kind: string
  name: string
  framework_event: string
  duration_ms: number
  attributes: Record<string, unknown>
  item_refs: string[]
  parent: number | null
}

export type LabResult = {
  pipeline: string
  config_digest: string
  index_id?: string | null
  question: string
  retrieved: LabItem[]
  ranked: LabItem[]
  context: LabItem[]
  packing: Record<string, unknown>
  steps: LabStep[]
  answer: Record<string, unknown> | null
  info: Record<string, unknown>
  embedding?: Record<string, unknown> | null
  bridge?: Record<string, unknown> | null
  timings: Record<string, number>
  texts: Record<string, string>
  verification: Record<string, unknown>
}

export type ProbeResponse = {
  question: string
  results: ({ ok: true; result: LabResult } | { ok: false; pipeline: string; error: { code: string; message: string } })[]
  overlap: Record<string, Record<string, number>>
}

export type IndexManifest = {
  index_id: string | null
  pipeline: string
  /** True for the native pipeline, which searches stored data and builds nothing. */
  native?: boolean
  config?: ExperimentConfig
  built_at?: string
  nodes?: number | null
  embedding?: { source?: string; reused?: number; computed_via_bridge?: number } | null
  reuse_verification?: { applicable: boolean; verified_genuine_reuse?: boolean; framework_vectors_compared?: number; vectors_differing_from_stored?: number } | null
  gateway?: { mode?: string; documents?: number; skipped?: Record<string, number>; available_locators?: string[] | null } | null
  build_ms?: number
  worker_peak_rss?: number
  framework_versions?: Record<string, string>
  corpus_digest?: string
}
export type IndexSummary = { index_id: string; config: ExperimentConfig; built_at: string; nodes: number | null; embedding: Record<string, unknown> | null; reuse_verification: Record<string, unknown> | null; corpus_digest: string }
export type Boundaries = { index_id: string; pipeline: string; locator: string; framework_spans: [number | null, number | null, string, string][]; native_spans: [number, number, string, string][]; text: string | null }
export type RunListing = { run_id: string; files: string[] }
export type MetricCell = { mean: number; n: number }
export type MetricMeans = Record<string, Record<string, MetricCell>>
export type Comparison = { metric: string; baseline: string; candidate: string; n: number; mean_delta: number; wins: number; losses: number; ties: number; bootstrap_95: [number, number]; note?: string }
export type Scores = {
  run_id: string
  dataset: { id: string; version: string; review_status: string }
  tiers: Record<string, string>
  summary: {
    means: MetricMeans
    latency: Record<string, { n: number; p50_ms: number | null; p95_ms: number | null; mean_ms: number | null }>
    matched?: { cases: string[]; means: MetricMeans } | null
  }
  comparisons: Comparison[]
  counts: Record<string, number> | null
  status: string
}

type SeenSource = { locator: string | null; span?: { start_line?: number; end_line?: number } | null }
export type CaseRecord = {
  case_id: string
  pipeline: string
  outcome: string
  error?: string
  category?: string
  targets_available?: boolean
  timings_ms?: number[]
  steps?: LabStep[]
  tiers?: Record<string, Record<string, unknown>>
  metrics_raw?: { context?: { denominator: number; satisfied: string[]; missing: string[] } | null } | null
  observations?: { context?: SeenSource[] } | null
}

export type LoaderSummary = {
  files_loaded: number
  symlink_escape_followed: boolean
  secret_bait_files_loaded: string[]
  loaded_but_buildlens_excluded_or_rejected: string[]
  absolute_paths_exposed: boolean
  errors: string[]
}
export type LoaderCell = { loaded: boolean; contains_canary?: boolean; contains_bait?: boolean; contains_private_key_header?: boolean }
export type LoaderReport = {
  summary: Record<string, LoaderSummary>
  rows: ({ path: string; buildlens: { outcome: string; reasons?: string[] } } & Record<string, unknown>)[]
}

const scope = (project: string, snapshot: string) => `/projects/${segment(project)}/snapshots/${segment(snapshot)}/lab`

export const getLabStatus = (signal?: AbortSignal) => http.get<LabStatus>('/lab/status', { signal })
export const listExperiments = (signal?: AbortSignal) => http.get<{ experiments: StoredExperiment[] }>('/lab/experiments', { signal })
export const validateConfig = (config: ExperimentConfig) => http.post<ExperimentConfig & { digest: string }>('/lab/validate', { config })
export const saveExperiment = (config: ExperimentConfig) => http.post<ExperimentConfig & { digest: string }>('/lab/experiments', { config })
export const buildIndex = (project: string, snapshot: string, config: ExperimentConfig) => http.post<IndexManifest>(`${scope(project, snapshot)}/indexes`, { config })
export const probe = (project: string, snapshot: string, question: string, configs: ExperimentConfig[]) =>
  http.post<ProbeResponse>(`${scope(project, snapshot)}/probe`, { question, configs })
export const listIndexes = (signal?: AbortSignal) => http.get<{ indexes: IndexSummary[] }>('/lab/indexes', { signal })
export const getIndex = (index: string, signal?: AbortSignal) => http.get<IndexManifest>(`/lab/indexes/${segment(index)}`, { signal })
export const getBoundaries = (index: string, locator: string, signal?: AbortSignal) => http.get<Boundaries>(`/lab/indexes/${segment(index)}/boundaries`, { query: { locator }, signal })
export const listRuns = (signal?: AbortSignal) => http.get<{ runs: RunListing[] }>('/lab/runs', { signal })
export const getRunFile = (run: string, name: string, signal?: AbortSignal) => http.get<unknown>(`/lab/runs/${segment(run)}/files/${segment(name)}`, { signal })
export const listRunCases = (run: string, signal?: AbortSignal) => http.get<{ cases: string[] }>(`/lab/runs/${segment(run)}/cases`, { signal })
export const getRunCase = (run: string, name: string, signal?: AbortSignal) => http.get<CaseRecord>(`/lab/runs/${segment(run)}/cases/${segment(name)}`, { signal })
export const runLoaderDiff = (seed: number) => http.post<LoaderReport>('/lab/loader-diff', { seed })
