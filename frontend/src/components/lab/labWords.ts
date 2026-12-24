import type { Tone } from '../../ui'
import { sentence } from '../evidence/format'

export const FAMILY: Record<string, string> = { native: 'BuildLens', langchain: 'LangChain', llamaindex: 'LlamaIndex', langchain_postgres: 'LangChain Postgres' }
export const CORPUS: Record<string, string> = { native_chunks: 'BuildLens pieces', artifact_sources: 'Whole files', synthetic_sandbox: 'Synthetic files' }
export const VECTORS: Record<string, string> = {
  'reuse-stored': 'Stored by BuildLens', 'reuse-or-compute': 'Stored, or computed when missing',
  compute: 'Computed for this index', 'deterministic-fake': 'Fake, for testing only',
}

/** How far a measure can be trusted. */
export const TIERS: Record<string, string> = {
  approved: 'Judged by people', span: 'Coverage of approved evidence', derived: 'Derived, not approved by people', constructed: 'Synthetic cases',
}

const MEASURES: Record<string, string> = {
  MRR: 'First relevant result (MRR)', recall: 'Relevant results found (recall)', precision: 'Relevant share of results (precision)',
  judgment_coverage: 'Share of results that were judged', evidence_coverage: 'Required evidence found', evidence_complete: 'All required evidence found',
  context_coverage: 'Required evidence delivered', context_complete: 'All required evidence delivered', context_kib: 'Size of the context, KiB', context_coverage_per_kib: 'Required evidence per KiB',
}

/** `span:evidence_coverage@5` becomes "Required evidence found, top 5". */
export function measureName(key: string): string {
  const [base, depth] = key.slice(key.indexOf(':') + 1).replace(/^derived_/, '').split('@')
  return `${MEASURES[base] ?? sentence(base)}${depth ? `, top ${depth}` : ''}`
}
export const tierOf = (key: string) => key.slice(0, Math.max(0, key.indexOf(':')))

export const RUN_STATUS: Record<string, { tone: Tone; text: string; reason: string }> = {
  completed: { tone: 'ok', text: 'Completed', reason: 'The code it searched stayed the same during the run.' },
  authority_changed: { tone: 'warn', text: 'The code changed during the run', reason: 'Results from before and after the change are mixed. Do not compare them.' },
}
