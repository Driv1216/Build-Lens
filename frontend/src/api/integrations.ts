import type { OperatorSession } from './build'
import { operatorRequest, requestId, segment, type Json, type Page } from './operator'

/** Stage 35 governed connections. Shapes mirror backend/src/buildlens/api/external_routes.py. */

export type Provider = 'github' | 'github_actions' | 'jira' | 'confluence' | 'grafana_cloud' | 'google_cloud'
export const PROVIDERS: Provider[] = ['github', 'github_actions', 'jira', 'confluence', 'grafana_cloud', 'google_cloud']

export type IntegrationStatus = {
  connections_enabled: boolean; writes_enabled: boolean; ci_enabled: boolean
  review_publication_enabled: boolean; secret_store: string; secret_store_available: boolean
  mcp_sdk: Json; operator_trust: string
  permits: { minted: number; redeemed: number; refused: number }
}

export type OperationSpec = {
  name: string; protocol: 'mcp' | 'rest'
  effect: 'discovery' | 'remote_read' | 'remote_mutation'; description: string
  requires_ci_profile: boolean; sends_project_data: boolean; arguments: Json[]
}
export type ProviderProfile = {
  provider: Provider; title: string; protocols: string[]; default_origins: string[]
  audience: string; scopes: string[]; permission_groups: string[]; operations: OperationSpec[]
  read_only: boolean
}

export type CredentialRef = { store: string; key: string } & Json

export type Connection = {
  id: string; provider: Provider; protocol: 'mcp' | 'rest'; origin: string; resource: string
  tenant: string; audience: string; subject: string | null; scopes: string[]
  protocol_version: string | null; grant_generation: number
  status: 'pending_authorization' | 'active' | 'suspended' | 'revoked'
  remote_revocation: 'not_requested' | 'confirmed' | 'unconfirmed'
  created_at: string; revoked_at: string | null; revision: number; metadata: Json
}

export type CatalogEntry = {
  id: string; kind: 'tool' | 'resource' | 'prompt'; name: string
  review_status: 'quarantined' | 'approved' | 'rejected'; quarantine_reasons: string[]
  blockers: string[]; mapped_operation: string | null; entry_digest: string
  protocol_version: string; observed_at: string; expires_at: string; fresh: boolean
  normalized: Json
}
export type Catalog = { connection: Connection; namespace: string; entries: CatalogEntry[] } & Json

export type Preview = {
  id: string; connection: string; provider: Provider; operation: string
  effect: 'discovery' | 'remote_read' | 'remote_mutation'; resource: string; target: string
  target_revision: string | null; payload: Json; disclosure: Json; side_effects: string[]
  max_effect: string; created_at: string; expires_at: string
  state: 'open' | 'approved' | 'invalidated' | 'expired'; digest: string
} & Json

export type AttemptState =
  | 'admitted' | 'dispatching' | 'denied' | 'cancelled_before_send' | 'provider_rejection'
  | 'json_rpc_error' | 'tool_error' | 'malformed_response' | 'succeeded' | 'delivery_unknown'
export type Attempt = {
  id: string; approval: string; preview: string; connection: string; operation: string
  target_key: string; state: AttemptState; failure_class: string | null
  reconciliation: 'not_required' | 'pending' | 'confirmed_delivered' | 'confirmed_not_delivered' | 'ambiguous'
  remote_ids: Json; observed_at: string | null; created_at: string; updated_at: string; revision: number
}

export type CIProfile = {
  id: string; connection: string; repository: string; workflow_path: string; workflow_digest: string
  protected_ref: string; resolved_commit: string; runner_class: string; job_graph: string[]
  token_permissions: Record<string, 'none' | 'read'>; production_secrets: boolean
  cloud_identity: boolean; privileged_followup: boolean; deploy_path: boolean
  downstream_reviewed: boolean
  review_status: 'proposed' | 'approved' | 'suspended' | 'rejected'; revision: number
  /** Exact profile digest a terminal approval must name. */
  digest: string
} & Json

export type AuditEvent = {
  id: string; at: string; actor: string; auth_channel: string; operator_trust: string
  action: string; subject_kind: string; subject_id: string | null
  decision: 'allowed' | 'denied' | 'recorded'; code: string; references: Json
}

const pageQuery = (cursor?: string | null, limit = 25) => ({ cursor, limit })

export const integrations = {
  status: (s: OperatorSession, signal?: AbortSignal) =>
    operatorRequest<IntegrationStatus>(s, 'integrations/status', { signal }),
  profiles: (s: OperatorSession, signal?: AbortSignal) =>
    operatorRequest<ProviderProfile[]>(s, 'integrations/profiles', { signal }),
  connections: (s: OperatorSession, cursor?: string | null, signal?: AbortSignal) =>
    operatorRequest<Page<Connection>>(s, 'connections', { query: pageQuery(cursor), signal }),
  connection: (s: OperatorSession, id: string) =>
    operatorRequest<Connection>(s, 'connections/' + segment(id)),
  /** Terminal-only. A browser receives 403 with the exact confirmation digest. */
  createConnection: (s: OperatorSession, body: {
    provider: Provider; origin: string; resource: string; tenant: string; scopes: string[]
    credential_ref?: CredentialRef | null
  }) => operatorRequest<Connection>(s, 'connections', { body: { request_id: requestId(), ...body } }),
  discover: (s: OperatorSession, id: string, revision: number) =>
    operatorRequest<Json>(s, 'connections/' + segment(id) + '/discover', {
      body: { request_id: requestId(), expected_revision: revision } }),
  revoke: (s: OperatorSession, id: string, revision: number) =>
    operatorRequest<Connection>(s, 'connections/' + segment(id) + '/revoke', {
      body: { request_id: requestId(), expected_revision: revision } }),
  catalog: (s: OperatorSession, id: string) =>
    operatorRequest<Catalog>(s, 'connections/' + segment(id) + '/catalog'),
  /** Terminal-only. */
  reviewCatalog: (s: OperatorSession, id: string, revision: number,
    decisions: { entry: string; entry_digest: string; decision: 'approved' | 'rejected' }[]) =>
    operatorRequest<Json>(s, 'connections/' + segment(id) + '/catalog/review', {
      body: { request_id: requestId(), expected_revision: revision, decisions } }),
  ciProfiles: (s: OperatorSession, cursor?: string | null) =>
    operatorRequest<Page<CIProfile>>(s, 'ci-profiles', { query: pageQuery(cursor) }),
  /** Terminal-only. */
  approveCiProfile: (s: OperatorSession, id: string, digest: string, revision: number) =>
    operatorRequest<CIProfile>(s, 'ci-profiles/' + segment(id) + '/approve', {
      body: { request_id: requestId(), profile_digest: digest, expected_revision: revision } }),
  createPreview: (s: OperatorSession, body: {
    connection: string; operation: string; arguments: Json; expected_connection_revision: number
    ci_profile?: string | null
  }) => operatorRequest<Preview>(s, 'external/previews', { body: { request_id: requestId(), ...body } }),
  preview: (s: OperatorSession, id: string) =>
    operatorRequest<Preview>(s, 'external/previews/' + segment(id)),
  /** Approve the exact previewed digest. Delivery may be uncertain: keep the attempt ID. */
  approve: (s: OperatorSession, id: string, digest: string) =>
    operatorRequest<Attempt | Json>(s, 'external/previews/' + segment(id) + '/approve', {
      body: { request_id: requestId(), preview_digest: digest } }),
  attempts: (s: OperatorSession, cursor?: string | null) =>
    operatorRequest<Page<Attempt>>(s, 'external/attempts', { query: pageQuery(cursor) }),
  attempt: (s: OperatorSession, id: string) =>
    operatorRequest<Attempt>(s, 'external/attempts/' + segment(id)),
  reconcile: (s: OperatorSession, id: string, revision: number) =>
    operatorRequest<Attempt>(s, 'external/attempts/' + segment(id) + '/reconcile', {
      body: { request_id: requestId(), expected_revision: revision } }),
  audit: (s: OperatorSession, cursor?: string | null, signal?: AbortSignal) =>
    operatorRequest<Page<AuditEvent>>(s, 'external/audit', { signal, query: pageQuery(cursor) }),
}
