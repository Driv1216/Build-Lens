import { ApiError } from './client'
import type { OperatorSession } from './build'

/**
 * Shared transport for the Milestone G workspaces (/integrations, /skills, /reviews).
 *
 * The paired operator session is an HttpOnly cookie scoped to /api/v1; only its CSRF token
 * lives in component memory. Nothing here reads or writes localStorage or sessionStorage.
 * Every request is `cache: 'no-store'` and same-origin. Mutations carry `X-Build-CSRF`.
 */

export type OperatorErrorKind =
  | 'expired_pairing' | 'denial' | 'terminal_auth_required' | 'stale_authority'
  | 'revision_conflict' | 'duplicate_intent' | 'delivery_unknown' | 'unsupported_contract'
  | 'invalid' | 'not_found' | 'exhausted_budget' | 'disabled' | 'audit_unavailable'
  | 'unavailable' | 'unknown'

export class OperatorApiError extends ApiError {
  constructor(
    status: number,
    code: string,
    message: string,
    public readonly kind: OperatorErrorKind,
    /** Present on a 403 for a terminal-only request: confirm this exact digest in a terminal. */
    public readonly confirmationDigest: string | null,
    /** Present when delivery is uncertain: reconcile this attempt instead of retrying. */
    public readonly attempt: string | null,
    public readonly retryAfterSeconds: number | null,
  ) {
    super(status, code, message)
    this.name = 'OperatorApiError'
  }

  /** 401: the pairing expired or was revoked. All workspace state must be cleared. */
  get unpaired(): boolean { return this.status === 401 || this.kind === 'expired_pairing' }
  /** 503 with a *_DISABLED code: the feature flag is off on this server. */
  get disabled(): boolean { return this.status === 503 && this.code.endsWith('_DISABLED') }
  get terminalOnly(): boolean { return this.kind === 'terminal_auth_required' }

  /** The exact request this browser sent. The terminal reproduces the confirmation digest from it. */
  requestBody: unknown = null
  get requestId(): string | null {
    const body = this.requestBody
    return typeof body === 'object' && body !== null && 'request_id' in body
      && typeof (body as { request_id: unknown }).request_id === 'string'
      ? (body as { request_id: string }).request_id : null
  }
}

const KINDS: ReadonlySet<string> = new Set([
  'expired_pairing', 'denial', 'terminal_auth_required', 'stale_authority', 'revision_conflict',
  'duplicate_intent', 'delivery_unknown', 'unsupported_contract', 'invalid', 'not_found',
  'exhausted_budget', 'disabled', 'audit_unavailable', 'unavailable',
])

function field(detail: unknown, name: string): string | null {
  if (typeof detail !== 'object' || detail === null || !(name in detail)) return null
  const value = (detail as Record<string, unknown>)[name]
  return typeof value === 'string' ? value : null
}

export async function toOperatorError(response: Response): Promise<OperatorApiError> {
  const body: unknown = await response.json().catch(() => null)
  const detail = typeof body === 'object' && body !== null && 'detail' in body
    ? (body as { detail: unknown }).detail : null
  const code = field(detail, 'code') ?? (typeof detail === 'string' ? detail : 'HTTP_ERROR')
  const kindValue = field(detail, 'kind')
  const kind = (kindValue && KINDS.has(kindValue) ? kindValue : 'unknown') as OperatorErrorKind
  const retry = Number(response.headers.get('Retry-After'))
  const message = field(detail, 'message') ?? code.replaceAll('_', ' ').toLowerCase()
  return new OperatorApiError(
    response.status, code, message, kind, field(detail, 'confirmation_digest'),
    field(detail, 'attempt'), Number.isFinite(retry) && retry > 0 ? retry : null,
  )
}

export type Page<T> = { items: T[]; cursor: string | null }
export type Json = Record<string, unknown>

type Options = { method?: 'GET' | 'POST'; body?: unknown; signal?: AbortSignal; query?: Record<string, string | number | boolean | null | undefined> }

export async function operatorRequest<T>(session: OperatorSession, path: string, options: Options = {}): Promise<T> {
  const method = options.method ?? (options.body === undefined ? 'GET' : 'POST')
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(options.query ?? {})) {
    if (value !== null && value !== undefined && value !== '') params.set(key, String(value))
  }
  const query = params.toString()
  const search = query ? '?' + query : ''
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  if (method !== 'GET') headers['X-Build-CSRF'] = session.csrf
  const response = await fetch(
    '/api/v1/projects/' + encodeURIComponent(session.project) + '/' + path + search, {
      method, headers, signal: options.signal, credentials: 'same-origin', cache: 'no-store',
      body: method === 'GET' ? undefined : JSON.stringify(options.body ?? {}),
    })
  if (!response.ok) {
    const error = await toOperatorError(response)
    if (method !== 'GET') error.requestBody = options.body ?? {}
    throw error
  }
  return response.json() as Promise<T>
}

/** A fresh idempotency key for one user intent. Reuse it only to retry the identical request. */
export function requestId(): string {
  return crypto.randomUUID()
}

export function segment(value: string): string {
  return encodeURIComponent(value)
}
