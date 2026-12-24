import { useMutation, useMutationState, useQueries, useQuery, useQueryClient, type Mutation } from '@tanstack/react-query'
import { buildArchitecture, getArchitecture } from '../api/architecture'
import { getEmbeddings, prepareEmbeddings } from '../api/embeddings'
import { buildFlow, buildFlowEvidence, getFlow, getFlowEvidence } from '../api/flow'
import { ApiError, http } from '../api/http'
import { getLedger, type Ledger } from '../api/jobs'
import { keys } from '../api/keys'
import type { ProcessingStatus } from '../api/processing'
import { buildCatalog, getCatalog } from '../api/semantic'
import { createSnapshot, type Snapshot } from '../api/snapshots'
import { announce } from '../ui/announce'
import { STAGES, fromLedger, readiness, type Readiness, type StageId, type Statuses, type StructureStatus } from './readiness'

type SnapshotStage = Exclude<StageId, 'snapshot'>
const base = (project: string, snapshot: string) => `/projects/${project}/snapshots/${snapshot}`

const LOAD: { [K in SnapshotStage]: (project: string, snapshot: string, signal: AbortSignal) => Promise<NonNullable<Statuses[K]>> } = {
  structure: (p, s, signal) => http.get<StructureStatus>(`${base(p, s)}/structure/status`, { signal }),
  processing: (p, s, signal) => http.get<ProcessingStatus>(`${base(p, s)}/processing`, { signal }),
  catalog: getCatalog,
  flow_evidence: getFlowEvidence,
  embeddings: getEmbeddings,
  architecture: getArchitecture,
  flow: getFlow,
}
const RUN: Record<SnapshotStage, (project: string, snapshot: string) => Promise<unknown>> = {
  structure: (p, s) => http.post(`${base(p, s)}/structure`),
  processing: (p, s) => http.post(`${base(p, s)}/processing`),
  catalog: buildCatalog,
  flow_evidence: buildFlowEvidence,
  embeddings: prepareEmbeddings,
  architecture: buildArchitecture,
  flow: buildFlow,
}
const SNAPSHOT_STAGES = Object.keys(LOAD) as SnapshotStage[]

type Variables = { stage: StageId; snapshot: string }
export type StageFailure = { stage: StageId; error: unknown; outcomeUnknown: boolean }

/**
 * Runs one stage. The mutation lives in the app's client, so leaving the page neither cancels it
 * nor loses its result, and every finished stage refreshes the readiness of all the others.
 */
export function useRunStage(project: string, onSnapshot?: (snapshot: Snapshot) => void) {
  const client = useQueryClient()
  return useMutation({
    mutationKey: keys.runStage(project),
    mutationFn: ({ stage, snapshot }: Variables): Promise<unknown> =>
      stage === 'snapshot' ? createSnapshot(project) : RUN[stage](project, snapshot),
    onSuccess: (value, { stage }) => {
      if (stage === 'snapshot') {
        client.setQueryData(keys.latestSnapshot(project), value as Snapshot)
        onSnapshot?.(value as Snapshot)
      }
      announce(`${STAGES[stage].label} finished.`)
    },
    onError: (error, { stage }) => announce(lostResponse(error)
      ? `${STAGES[stage].label}: the outcome is unknown. Reading its status again.` : `${STAGES[stage].label} did not finish.`),
    onSettled: (_value, _error, { stage }) => Promise.all([
      client.invalidateQueries({ queryKey: ['project', project, 'readiness'] }),
      client.invalidateQueries({ queryKey: ['project', project, 'entities'] }),
      stage === 'snapshot' ? client.invalidateQueries({ queryKey: keys.latestSnapshot(project) }) : null,
    ]),
  })
}

/** The connection dropped after the request left. The server may have finished the work. */
export function lostResponse(error: unknown): boolean {
  return error instanceof ApiError && error.kind === 'offline'
}

/** Stages this tab started for one snapshot, including any started before a navigation. */
export function useStageRuns(project: string, snapshot: string): { running: Set<StageId>; failures: StageFailure[] } {
  const states = useMutationState({
    filters: { mutationKey: keys.runStage(project) },
    select: mutation => (mutation as Mutation<unknown, Error, Variables>).state,
  })
  const mine = states.filter(state => state.variables && (state.variables.stage === 'snapshot' || state.variables.snapshot === snapshot))
  const last = new Map<StageId, (typeof mine)[number]>()
  for (const state of mine) {
    const known = last.get(state.variables!.stage)
    if (!known || state.submittedAt >= known.submittedAt) last.set(state.variables!.stage, state)
  }
  const running = new Set<StageId>()
  const failures: StageFailure[] = []
  for (const [stage, state] of last) {
    if (state.status === 'pending') running.add(stage)
    if (state.status === 'error') failures.push({ stage, error: state.error, outcomeUnknown: lostResponse(state.error) })
  }
  return { running, failures }
}

export type LiveReadiness = Readiness & {
  errors: { stage: StageId; error: unknown }[]
  refetch: () => void
}

/**
 * The server's ledger. It does not poll: the jobs watcher refreshes it when a job changes. A server
 * without the endpoint answers 404, and callers fall back to the per-stage reads.
 */
export function useLedger(project: string) {
  return useQuery({
    queryKey: keys.ledger(project), refetchOnWindowFocus: true, staleTime: 2000,
    queryFn: ({ signal }): Promise<Ledger> => getLedger(project, signal),
  })
}

/**
 * Where every stage of the snapshot on screen stands. The ledger covers only the latest snapshot,
 * so an older one is read stage by stage.
 */
export function useReadiness(project: string, snapshotId: string, snapshot: Snapshot | null | undefined): LiveReadiness & { ledger: Ledger | null } {
  const runs = useStageRuns(project, snapshotId)
  const client = useQueryClient()
  const ledger = useLedger(project)
  const covered = ledger.data !== undefined && (ledger.data.snapshot?.id ?? '') === snapshotId
  const separate = Boolean(snapshotId) && !covered && (ledger.data !== undefined || ledger.error !== null)
  const results = useQueries({
    queries: SNAPSHOT_STAGES.map(stage => ({
      queryKey: keys.stage(project, snapshotId, stage), enabled: separate, refetchOnWindowFocus: true,
      queryFn: ({ signal }: { signal: AbortSignal }): Promise<unknown> => LOAD[stage](project, snapshotId, signal),
    })),
  })
  const refetch = () => { void client.invalidateQueries({ queryKey: ['project', project, 'readiness'] }) }
  if (covered) return { ...fromLedger(ledger.data, runs.running), errors: [], refetch, ledger: ledger.data }
  const statuses: Statuses = { snapshot }
  SNAPSHOT_STAGES.forEach((stage, index) => { Object.assign(statuses, { [stage]: results[index].data }) })
  return {
    ...readiness(statuses, runs.running),
    errors: SNAPSHOT_STAGES.flatMap((stage, index) => results[index].error ? [{ stage, error: results[index].error }] : []),
    refetch, ledger: ledger.data ?? null,
  }
}
