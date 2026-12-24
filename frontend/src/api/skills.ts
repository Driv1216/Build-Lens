import type { OperatorSession } from './build'
import { operatorRequest, requestId, segment, type Json, type Page } from './operator'

/** Stage 36 skills. Shapes mirror backend/src/buildlens/api/skills_routes.py and skills_schemas.py. */

export type SkillSource = 'builtin' | 'project' | 'third_party'
export type TrustStatus = 'quarantined' | 'approved' | 'rejected' | 'revoked'

export type Provenance = {
  origin: 'builtin' | 'zip' | 'github' | 'project_snapshot'; publisher_claim: string | null
  verified_origin: boolean; signer_verification: 'unavailable' | 'verified' | 'failed'
  details: Json; gaps: string[]
}
export type PackageFile = { path: string; role: string; digest: string; bytes?: number } & Json

export type SkillVersion = {
  id: string; package: string; source: SkillSource; namespace: string; name: string
  version: string; title: string; description: string; qualified_name: string
  content_digest: string; closure_digest: string; provenance: Provenance; license: string | null
  files: PackageFile[]; scripts: string[]; requested_operations: string[]
  unsupported_steps: string[]; guidance_only: boolean; trust_status: TrustStatus
  executable: boolean; untrusted_text: boolean; created_at: string; revision: number
  dependencies: Json[]
}
export type SkillDetail = SkillVersion & {
  trust_events: Json[]; dependents: string[]
  file?: { path: string; role: string; inert: boolean; untrusted: boolean; text: string | null; bytes: number }
}
export type DiscoveryItem = {
  id: string; name: string; version: string; description: string; source: SkillSource
  guidance_only: boolean; closure_digest: string; matched: string[]
}

export type ImportSession = {
  id: string; state: 'open' | 'complete' | 'committed' | 'rejected' | 'expired'
  expected_total_bytes: number; expected_digest: string; received_bytes: number
  next_offset: number; chunks: number; publisher_claim: string | null; expires_at: string
  committed_version: string | null; rejection_reason: string | null; revision: number
  chunk_bytes?: number
}

export type RunState = 'ready' | 'waiting_approval' | 'running' | 'completed' | 'failed' | 'blocked' | 'partial' | 'cancelled'
export type RunStep = {
  ordinal: number; status: string; outcome: string | null; code: string | null; gaps: string[]
  spec: { name: string; operation: string; capability: string; mandatory: boolean; available: boolean; unavailable_reason: string | null }
  link: Json | null; waiting: Json | null
}
export type SkillRun = {
  id: string; version: string; qualified_name: string; closure_digest: string; snapshot: string
  state: RunState; verification_outcome: 'passed' | 'failed' | 'unverified' | 'unavailable'
  code: string | null; created_at: string; updated_at: string; revision: number
  steps?: RunStep[]; unavailable_operations?: string[]
  pending_decisions?: { ordinal: number; name: string; waiting: Json | null }[]
  time_remaining_seconds?: number; result?: Json | null
}

export type SkillAuditEvent = {
  id: string; at: string; actor: string; auth_channel: string; action: string
  subject_kind: string; subject_id: string | null; decision: string; code: string
}

export const skills = {
  discovery: (s: OperatorSession, q?: string, signal?: AbortSignal) =>
    operatorRequest<{ items: DiscoveryItem[] } & Json>(s, 'skills', { query: { view: 'discovery', q }, signal }),
  inventory: (s: OperatorSession, cursor?: string | null, signal?: AbortSignal) =>
    operatorRequest<Page<SkillVersion>>(s, 'skills', { query: { view: 'inventory', cursor, limit: 25 }, signal }),
  version: (s: OperatorSession, id: string, file?: string) =>
    operatorRequest<SkillDetail>(s, 'skills/versions/' + segment(id), { query: { file } }),
  diff: (s: OperatorSession, id: string, against?: string) =>
    operatorRequest<Json>(s, 'skills/versions/' + segment(id) + '/diff', { query: { against } }),
  audit: (s: OperatorSession, cursor?: string | null, signal?: AbortSignal) =>
    operatorRequest<Page<SkillAuditEvent>>(s, 'skills/audit', { signal, query: { cursor, limit: 25 } }),
  openUpload: (s: OperatorSession, bytes: number, digest: string, publisherClaim?: string) =>
    operatorRequest<ImportSession>(s, 'skills/imports/sessions', { body: {
      request_id: requestId(), expected_total_bytes: bytes, expected_digest: digest,
      publisher_claim: publisherClaim || null } }),
  uploadChunk: (s: OperatorSession, session: string, offset: number, data: string, revision: number) =>
    operatorRequest<ImportSession>(s, 'skills/imports/sessions/' + segment(session) + '/chunks', {
      body: { request_id: requestId(), offset, data, expected_revision: revision } }),
  commitUpload: (s: OperatorSession, session: string, revision: number) =>
    operatorRequest<Json>(s, 'skills/imports/sessions/' + segment(session) + '/commit', {
      body: { request_id: requestId(), expected_revision: revision } }),
  importGithub: (s: OperatorSession, root: string, attempts: string[], publisherClaim?: string) =>
    operatorRequest<Json>(s, 'skills/imports/github', { body: {
      request_id: requestId(), root, attempts, publisher_claim: publisherClaim || null } }),
  importProject: (s: OperatorSession, snapshot: string, directory?: string) =>
    operatorRequest<Json>(s, 'skills/imports/project', { body: {
      request_id: requestId(), snapshot, ...(directory ? { directory } : {}) } }),
  /** Terminal-only. A browser receives 403 with the exact confirmation digest. */
  trust: (s: OperatorSession, id: string, decision: 'approved' | 'guidance_only' | 'rejected' | 'rolled_back',
    closureDigest: string, revision: number, note?: string) =>
    operatorRequest<Json>(s, 'skills/versions/' + segment(id) + '/trust', { body: {
      request_id: requestId(), decision, closure_digest: closureDigest, expected_revision: revision,
      note: note || null } }),
  /** Terminal-only. */
  revoke: (s: OperatorSession, id: string, closureDigest: string, revision: number, note?: string) =>
    operatorRequest<Json>(s, 'skills/versions/' + segment(id) + '/revoke', { body: {
      request_id: requestId(), closure_digest: closureDigest, expected_revision: revision,
      note: note || null } }),
  runs: (s: OperatorSession, cursor?: string | null) =>
    operatorRequest<Page<SkillRun>>(s, 'skill-runs', { query: { cursor, limit: 25 } }),
  run: (s: OperatorSession, id: string) => operatorRequest<SkillRun>(s, 'skill-runs/' + segment(id)),
  handoffs: (s: OperatorSession, id: string) =>
    operatorRequest<Json>(s, 'skill-runs/' + segment(id) + '/handoffs'),
  createRun: (s: OperatorSession, body: { version: string; closure_digest: string; snapshot: string; inputs: Json }) =>
    operatorRequest<SkillRun>(s, 'skill-runs', { body: { request_id: requestId(), ...body } }),
  advance: (s: OperatorSession, id: string, revision: number) =>
    operatorRequest<SkillRun>(s, 'skill-runs/' + segment(id) + '/advance', {
      body: { request_id: requestId(), expected_revision: revision } }),
  cancel: (s: OperatorSession, id: string, revision: number) =>
    operatorRequest<SkillRun>(s, 'skill-runs/' + segment(id) + '/cancel', {
      body: { request_id: requestId(), expected_revision: revision } }),
}
