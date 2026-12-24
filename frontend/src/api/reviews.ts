import type { OperatorSession } from './build'
import { operatorRequest, requestId, segment, type Json, type Page } from './operator'

/** Stage 37 semantic reviews. Shapes mirror backend/src/buildlens/api/reviews_routes.py and reviews_schemas.py. */

export type MatcherMode = 'exact' | 'calibrated'
export type Origin =
  | { kind: 'snapshots'; base: string; head: string }
  | { kind: 'build'; run: string; checkpoint: string }
  | { kind: 'patch'; base: string; patch: string }
  | { kind: 'github_pr'; connection: string; pull_number: number; pull_request: string; files: string[]; base_snapshot?: string | null; head_snapshot?: string | null }

export type PathStatus = 'added' | 'removed' | 'modified' | 'renamed' | 'binary' | 'generated' | 'excluded' | 'unavailable'
export const PATH_STATUSES: PathStatus[] = ['added', 'removed', 'modified', 'renamed', 'binary', 'generated', 'excluded', 'unavailable']

export type Coverage = {
  manifest: 'complete' | 'truncated' | 'partial' | 'metadata_only'; listed_paths: number
  observed_total: number | null; unknown_paths: boolean; eligible: number; analyzed: number
  semantic_ratio: number; impact: 'complete' | 'partial' | 'none'; impact_frontier: number
  execution: 'observed' | 'partial' | 'none'; continuation: string | null; caps_reached: string[]
  unassessed_paths?: number
}
export type Recommendation = {
  outcome: 'request_changes' | 'comment' | 'incomplete' | 'no_blocking_findings'
  clearance: 'cleared' | 'withheld'; policy: string | null; policy_revision: number | null
  policy_digest?: string | null
  matched_rules: string[]; withheld: string[]; system_restrictions: string[]
  decisions: { finding: string; disposition: string; reasons: string[]; exception?: string | null }[]
  enforcement?: 'advisory' | 'enforced'
  would_block?: string[]
  limits?: string[]
}
export type Publication = {
  id: string; review: string; repository: string; pull_number: number; commit: string
  event: 'COMMENT' | 'APPROVE' | 'REQUEST_CHANGES'; findings: string[]; body_digest: string
  external_attempt: string | null
  state: 'previewed' | 'published' | 'published_stale' | 'delivery_unknown' | 'invalidated' | 'failed'
  observed_head: string | null; code: string | null; digest: string; revision: number
  current_head_clearance: string; body?: string
}
export type ReviewRun = {
  id: string; origin: Origin['kind']; series: string | null
  state: 'completed' | 'partial' | 'metadata_only' | 'failed'; matcher_mode: MatcherMode
  coverage: Coverage; recommendation: Recommendation; counts: Record<string, number>
  comparison: { manifest: string; metadata_only: boolean; introduction_claims: boolean; gaps: string[]; digest: string } & Json
  impact: { coverage: string; frontier: string[]; affected_tests: Json[]; caps_reached: string[] } & Json
  evaluated: Record<string, string>; gaps: string[]; created_at: string; revision: number
  model_pass: string; history?: Json[]; publications?: Publication[]
}
export type PathRow = {
  ordinal: number; path: string; previous_path: string | null; change: string; status: PathStatus
  eligibility: string; parse_status: string; proof_coverage: string; language: string | null
  source: string; gap_reason: string | null
}
export type Declaration = { key: string; side: 'base' | 'head'; path: string; qualified_name: string; kind: string; line: number }
export type DeclarationMatch = {
  ordinal: number; kind: string; stage: 'exact' | 'calibrated' | 'none'; base: string | null; head: string | null
  confidence: 'exact' | 'heuristic' | 'none'; score: number | null; lead: number | null
  candidates: { key: string; score: number }[]; note: string
}
export type Anchor = { path: string; line: number | null; end_line: number | null; revision: string | null }
export type Finding = {
  id: string; rule: string; family: string; severity: 'critical' | 'high' | 'medium' | 'low'
  evidence_class: 'demonstrated' | 'supported_risk' | 'unresolved_or_conflicting' | 'unsupported'
  match_confidence: 'exact' | 'heuristic' | 'none'; introduced: string
  history: 'open' | 'recurring' | 'resolved' | 'unassessed'; before: Anchor | null; after: Anchor | null
  triggering: string; expected: string; observed: string; correction: string; verification: string
  counterevidence: { kind: string; reference: string }[]; uncertainty: string[]
  independent_roots: number; decision: { disposition: string; reasons: string[] } | null
}
export type Policy = {
  id: string; revision: number; author: string; effective_at: string; body: Json; digest: string
  state: 'proposed' | 'active' | 'superseded'; record_revision: number
}
export type ReviewException = {
  id: string; owner: string; reason: string; rule: string; cause_fingerprint: string; policy: string
  expires_at: string; digest: string; state: 'proposed' | 'active' | 'expired' | 'revoked'
  record_revision: number; in_force: boolean
}
export type ReviewAuditEvent = { id: string; at: string; actor: string; auth_channel: string; action: string; subject_kind: string; decision: string; code: string }

type Cursor<T> = { items: T[]; after: number | string | null }

export const reviews = {
  create: (s: OperatorSession, body: { origin: Origin; series?: string | null; matcher_mode?: MatcherMode | null; cursor?: string | null }) =>
    operatorRequest<ReviewRun>(s, 'reviews', { body: { request_id: requestId(), ...body } }),
  list: (s: OperatorSession, cursor?: string | null, signal?: AbortSignal) =>
    operatorRequest<Page<ReviewRun>>(s, 'reviews', { query: { cursor, limit: 25 }, signal }),
  get: (s: OperatorSession, id: string) => operatorRequest<ReviewRun>(s, 'reviews/' + segment(id)),
  paths: (s: OperatorSession, id: string, status?: PathStatus | '', after = -1) =>
    operatorRequest<Cursor<PathRow>>(s, 'reviews/' + segment(id) + '/paths', { query: { status, after } }),
  declarations: (s: OperatorSession, id: string, side?: 'base' | 'head') =>
    operatorRequest<Cursor<Declaration>>(s, 'reviews/' + segment(id) + '/declarations', { query: { side } }),
  matches: (s: OperatorSession, id: string, kind?: string) =>
    operatorRequest<Cursor<DeclarationMatch> & { note: string }>(s, 'reviews/' + segment(id) + '/matches', { query: { kind } }),
  findings: (s: OperatorSession, id: string, includeUnsupported = false) =>
    operatorRequest<{ items: Finding[]; recommendation: Recommendation }>(s, 'reviews/' + segment(id) + '/findings', { query: { include_unsupported: includeUnsupported } }),
  audit: (s: OperatorSession, cursor?: string | null, signal?: AbortSignal) =>
    operatorRequest<Page<ReviewAuditEvent>>(s, 'reviews/audit', { signal, query: { cursor, limit: 25 } }),
  previewPublication: (s: OperatorSession, review: string, event: 'COMMENT' | 'REQUEST_CHANGES' | null, findings: string[] | null) =>
    operatorRequest<Publication>(s, 'reviews/' + segment(review) + '/publications', { body: { request_id: requestId(), event, findings } }),
  publication: (s: OperatorSession, id: string) => operatorRequest<Publication>(s, 'reviews/publications/' + segment(id)),
  approvePublication: (s: OperatorSession, id: string, digest: string, revision: number) =>
    operatorRequest<Publication>(s, 'reviews/publications/' + segment(id) + '/approve', { body: { request_id: requestId(), digest, expected_revision: revision } }),
  reconcilePublication: (s: OperatorSession, id: string, revision: number) =>
    operatorRequest<Publication>(s, 'reviews/publications/' + segment(id) + '/reconcile', { body: { request_id: requestId(), expected_revision: revision } }),
  proposePolicy: (s: OperatorSession, body: Json, effectiveAt?: string | null) =>
    operatorRequest<Policy>(s, 'review-policies', { body: { request_id: requestId(), body, effective_at: effectiveAt || null } }),
  policies: (s: OperatorSession, cursor?: string | null) =>
    operatorRequest<Page<Policy>>(s, 'review-policies', { query: { cursor, limit: 25 } }),
  activePolicy: (s: OperatorSession) => operatorRequest<{ active: Policy | null }>(s, 'review-policies/active'),
  previewPolicy: (s: OperatorSession, id: string) =>
    operatorRequest<{ policy: string; revision: number; digest: string; state: string; active: string | null; examples: Json[]; note: string }>(s, 'review-policies/' + segment(id) + '/preview', { query: { limit: 10 } }),
  /** Terminal-only. A browser receives 403 with the exact confirmation digest. */
  activatePolicy: (s: OperatorSession, id: string, digest: string, revision: number) =>
    operatorRequest<Policy>(s, 'review-policies/' + segment(id) + '/activate', { body: { request_id: requestId(), digest, expected_revision: revision } }),
  exceptions: (s: OperatorSession) => operatorRequest<{ items: ReviewException[] }>(s, 'review-policies/exceptions'),
  proposeException: (s: OperatorSession, finding: string, reason: string, expiresAt: string) =>
    operatorRequest<ReviewException>(s, 'review-policies/exceptions', { body: { request_id: requestId(), finding, reason, expires_at: expiresAt } }),
  /** Terminal-only. */
  activateException: (s: OperatorSession, id: string, digest: string, revision: number) =>
    operatorRequest<ReviewException>(s, 'review-policies/exceptions/' + segment(id) + '/activate', { body: { request_id: requestId(), digest, expected_revision: revision } }),
}
