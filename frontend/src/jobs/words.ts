import type { Job, WaitingReason } from '../api/jobs'
import type { Tone } from '../ui'

/** Job kinds as the readiness ledger names their stages. An unknown kind keeps the server's name. */
const KINDS: Record<string, string> = {
  'snapshot.create': 'Snapshot', 'structure.analyze': 'Structure', 'content.process': 'Content',
  'embeddings.prepare': 'Embeddings', 'catalog.build': 'Catalog', 'architecture.build': 'Architecture',
  'flow.evidence': 'Flow evidence', 'flow.build': 'Flow',
  'verification.shard': 'Verification check', 'verification.combine': 'Verification result',
}
export const jobName = (job: Pick<Job, 'kind'>) => KINDS[job.kind] ?? job.kind

export const WAITING: Record<WaitingReason, string> = {
  dependencies: 'Waiting for an earlier job', backoff: 'Waiting to try again', no_worker: 'No worker running',
  capacity: 'Waiting for a free slot', queued: 'Queued',
}

export function jobStatus(job: Job): { word: string; tone: Tone } {
  switch (job.state) {
    case 'running': return job.cancel_requested ? { word: 'Cancelling', tone: 'warn' } : { word: 'Running', tone: 'none' }
    case 'blocked': return { word: WAITING.dependencies, tone: 'none' }
    case 'ready': return { word: WAITING[job.waiting_reason ?? 'queued'], tone: job.waiting_reason === 'no_worker' ? 'warn' : 'none' }
    case 'succeeded': return job.result?.outcome === 'already_current' ? { word: 'Already current', tone: 'ok' }
      : job.result?.run_outcome === 'partial' ? { word: 'Finished, partial', tone: 'warn' } : { word: 'Finished', tone: 'ok' }
    case 'dead': return { word: 'Failed', tone: 'fail' }
    case 'cancelled': return { word: 'Cancelled', tone: 'none' }
    case 'dependency_failed': return { word: 'Not run: an earlier job failed', tone: 'fail' }
  }
}
