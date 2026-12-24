import type { BuildObligation, BuildStatus, EvidenceOrigin, Journal, ReportStatus, VerificationReport, VerificationSession } from '../../api/build'
import { phrase, plural, type Word } from '../operator/paired'

const known = <K extends string>(table: Record<K, Word>, key: string): Word => (table as Record<string, Word>)[key] ?? { word: phrase(key), tone: 'none' }

const RUNS: Record<BuildStatus, Word> = {
  approval_required: { word: 'Waiting for approval', tone: 'warn' },
  ready: { word: 'In progress', tone: 'none' },
  editing: { word: 'Edit not finished', tone: 'warn' },
  executing: { word: 'Diagnostic not settled', tone: 'warn' },
  recovery_required: { word: 'Needs recovery', tone: 'warn' },
  ready_for_verification: { word: 'Implemented', tone: 'none' },
  applied: { word: 'Applied', tone: 'none' },
  cancelled: { word: 'Cancelled', tone: 'none' },
}
export const runWord = (status: string) => known(RUNS, status)

const SESSIONS: Record<VerificationSession['status'], Word> = {
  approval_required: { word: 'Waiting for approval', tone: 'warn' },
  approved: { word: 'Approved, checks remain', tone: 'none' },
  running: { word: 'A check is running or was interrupted', tone: 'warn' },
  complete: { word: 'Finished', tone: 'none' },
  cancelled: { word: 'Cancelled', tone: 'none' },
}
export const sessionWord = (status: string) => known(SESSIONS, status)

/** Only `verified` reads as a pass. */
const REPORTS: Record<ReportStatus, Word & { reason: string }> = {
  verified: { word: 'Verified', tone: 'ok', reason: 'Every mandatory obligation is supported by an admissible check, and the impact review is recorded.' },
  partially_verified: { word: 'Partially verified', tone: 'warn', reason: 'The mandatory checks passed, but at least one requirement for new behaviour has no check that failed before the change.' },
  failed: { word: 'Failed', tone: 'fail', reason: 'At least one mandatory obligation was refuted.' },
  partial: { word: 'Incomplete', tone: 'warn', reason: 'Some obligations have evidence and others do not.' },
  unverified: { word: 'Not verified', tone: 'warn', reason: 'No admissible evidence was recorded.' },
}
export const reportWord = (status: string): Word & { reason: string } =>
  (REPORTS as Record<string, Word & { reason: string }>)[status] ?? { word: phrase(status), tone: 'none', reason: 'This version of the page does not know this verdict.' }

export const ORIGINS: Record<EvidenceOrigin | 'none', Word> = {
  fail_to_pass: { word: 'Failed before, passes now', tone: 'ok' },
  new_target: { word: 'Did not exist before, passes now', tone: 'ok' },
  preserved_only: { word: 'Already passed before the change', tone: 'warn' },
  none: { word: 'No evidence', tone: 'warn' },
}
export const originWord = (origin: EvidenceOrigin | null | undefined) => ORIGINS[origin ?? 'none'] ?? known(ORIGINS, String(origin))

const OUTCOMES: Record<string, Word> = {
  satisfied: { word: 'Supported', tone: 'ok' }, violated: { word: 'Refuted', tone: 'fail' }, unresolved: { word: 'Unresolved', tone: 'warn' },
}
export const outcomeWord = (outcome: string) => known(OUTCOMES, outcome)
const REASONS: Record<string, string> = {
  supported: 'Every required check passed', refuted: 'A check contradicted it',
  conflicting_observations: 'The same check gave different answers', missing_admissible_evidence: 'No check of the required kind ran',
}
export const verdictReason = (reason: string) => REASONS[reason] ?? phrase(reason)

export const TIERS = ['A claim', 'An observed run', 'A controlled check', 'An independent probe']

const UNRUN: Record<string, string> = {
  no_policy: 'none were given to this session', environment_incompatible: 'the verification environment cannot run all of them', incomplete: 'some did not finish',
}
/** Whether the repository's own checks ran. It never says they passed: their outcomes are obligations. */
export function regressionText(regression: VerificationReport['regression']): Word {
  if (!regression) return { word: 'Not recorded by this version of the report', tone: 'none' }
  const ran = regression.executed.length ? `Ran: ${regression.executed.join(', ')}.` : ''
  if (regression.status === 'executed') return { word: `${ran} Their results are listed with the obligations.`.trim(), tone: 'none' }
  const missing = regression.not_executed.length ? ` Not run: ${regression.not_executed.join(', ')}.` : ''
  return { word: `Not executed: ${UNRUN[regression.reason ?? ''] ?? phrase(regression.reason ?? 'no reason given').toLowerCase()}.${ran ? ` ${ran}` : ''}${missing}`, tone: 'warn' }
}

/** Everything that limits a report, one line each. */
export function reportGaps(report: VerificationReport, obligations: BuildObligation[]): string[] {
  const name = (id: string) => obligations.find(item => item.id === id)?.property ?? id
  const requirement = (id: string) => obligations.find(item => item.source_requirement === id)?.property ?? id
  return [
    ...(report.obligations ?? []).filter(item => item.mandatory && item.outcome !== 'satisfied').map(item => `${outcomeWord(item.outcome).word}: ${name(item.obligation)}.`),
    ...(report.requirements ?? []).filter(item => item.origin !== 'fail_to_pass' && item.origin !== 'new_target')
      .map(item => `${item.origin === 'preserved_only' ? 'Only shown to be unchanged' : 'No evidence'}: ${requirement(item.requirement)}.`),
    ...(report.regression?.status === 'regression_not_executed' ? ['The repository’s own checks were not executed.'] : []),
    ...(report.scope?.material_impact_resolved === false ? ['The impact on other code was not reviewed.'] : []),
  ]
}

const JOURNALS: Record<Journal['status'], Word> = {
  preparing: { word: 'Stopped before any file changed place', tone: 'warn' },
  accepted: { word: 'Interrupted', tone: 'warn' },
  recovery_required: { word: 'Not finished', tone: 'warn' },
  applied_under_quiescence: { word: 'Applied', tone: 'ok' },
  restored: { word: 'Undone', tone: 'none' },
}
export const journalWord = (status: string) => known(JOURNALS, status)

const SKIPS: Record<string, string> = {
  CONTENT_CHANGED_BY_SOMEONE_ELSE: 'Someone else changed it since', RETAINED_VERSION_CHANGED: 'The kept version no longer matches',
}
export const skipReason = (code: string) => SKIPS[code] ?? phrase(code)

const BLOCKERS: Record<string, string> = {
  PARTIALLY_VERIFIED_REQUIRES_ACCEPTANCE: 'The result is only partially verified. Accept that below to continue.',
  CONTRADICTING_RECEIPT_UNEXPLAINED: 'A check contradicted this candidate. Explain it below to continue.',
}
export const blockerText = (code: string) => BLOCKERS[code] ?? phrase(code)

export const UNITS: Record<string, string> = {
  model_admissions: 'Model requests', model_tokens: 'Model tokens', edit_batches: 'Edit batches', diagnostic_jobs: 'Diagnostic runs',
  verification_jobs: 'Verification checks', active_seconds: 'Active seconds', repair_attempts_per_failure: 'Repair attempts per failure',
  source_bytes: 'Source bytes read', graph_pages: 'Graph pages read', output_bytes: 'Output bytes',
}
export const unit = (name: string) => UNITS[name] ?? phrase(name)

export function scopeText(scope: { paths: string[]; directories: string[] }): string {
  return [scope.paths.length ? plural(scope.paths.length, 'file') : '', scope.directories.length ? plural(scope.directories.length, 'folder') : ''].filter(Boolean).join(' and ') || 'no files'
}
export const bytes = (value: number) => value >= 1024 ** 2 ? `${(value / 1024 ** 2).toLocaleString(undefined, { maximumFractionDigits: 1 })} MiB` : value >= 1024 ? `${(value / 1024).toLocaleString(undefined, { maximumFractionDigits: 1 })} KiB` : `${value.toLocaleString()} bytes`
export const amount = (name: string, value: number) => name.endsWith('_bytes') ? bytes(value) : value.toLocaleString()
