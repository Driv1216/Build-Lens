/**
 * The only module that calls `fetch`. Requests are same-origin under /api/v1.
 *
 * Reads send no Content-Type, so they never trigger a preflight. Mutations are JSON, carry the
 * paired session's CSRF token when one is held, and are never retried here.
 * Every failure is an ApiError with one of nine kinds. The server's own message is kept.
 */

export const API_ROOT = '/api/v1'

export type FailureKind =
  | 'offline' | 'unpaired' | 'disabled' | 'not_found' | 'conflict' | 'prerequisite'
  | 'invalid' | 'refused' | 'server'

/** The finer classification some routers attach to `detail.kind`. */
export type ServerErrorKind =
  | 'expired_pairing' | 'denial' | 'terminal_auth_required' | 'stale_authority'
  | 'revision_conflict' | 'duplicate_intent' | 'delivery_unknown' | 'unsupported_contract'
  | 'invalid' | 'not_found' | 'exhausted_budget' | 'disabled' | 'audit_unavailable'
  | 'unavailable'

const SERVER_KINDS: ReadonlySet<string> = new Set<ServerErrorKind>([
  'expired_pairing', 'denial', 'terminal_auth_required', 'stale_authority', 'revision_conflict',
  'duplicate_intent', 'delivery_unknown', 'unsupported_contract', 'invalid', 'not_found',
  'exhausted_budget', 'disabled', 'audit_unavailable', 'unavailable',
])
const UNPAIRED_CODES: ReadonlySet<string> = new Set([
  'BUILD_OPERATOR_REQUIRED', 'BUILD_OPERATOR_SESSION_REQUIRED', 'BUILD_CSRF_REQUIRED',
])
const PREREQUISITE_CODE = /_(REQUIRED|STALE|NOT_READY|NOT_PREPARED|NOT_CONFIGURED|UNAVAILABLE)$/

export type FailureExtra = {
  serverKind?: ServerErrorKind | null
  /** Present on a refusal of a terminal-only decision: confirm this exact digest in a terminal. */
  confirmationDigest?: string | null
  /** Present when delivery is uncertain: reconcile this attempt instead of retrying. */
  attempt?: string | null
  retryAfterSeconds?: number | null
  /** The exact mutation body that was refused, so a terminal can confirm the same request. */
  requestBody?: unknown
}

function classify(status: number | null, code: string, server: ServerErrorKind | null): FailureKind {
  if (status === null || status === 0) return 'offline'
  if (server === 'expired_pairing' || status === 401 || UNPAIRED_CODES.has(code)) return 'unpaired'
  if (server === 'disabled' || (status === 503 && code.endsWith('_DISABLED'))) return 'disabled'
  if (status === 404 || status === 410) return 'not_found'
  if (status === 409 && PREREQUISITE_CODE.test(code)) return 'prerequisite'
  if (status === 409 || status === 412) return 'conflict'
  if (status === 403 || status === 429) return 'refused'
  if (status >= 400 && status < 500) return 'invalid'
  return 'server'
}

export class ApiError extends Error {
  readonly kind: FailureKind
  readonly serverKind: ServerErrorKind | null
  readonly confirmationDigest: string | null
  readonly attempt: string | null
  readonly retryAfterSeconds: number | null
  readonly requestBody: unknown

  constructor(readonly status: number | null, readonly code: string, message: string, extra: FailureExtra = {}) {
    super(message)
    this.name = 'ApiError'
    this.serverKind = extra.serverKind ?? null
    this.kind = classify(status, code, this.serverKind)
    this.confirmationDigest = extra.confirmationDigest ?? null
    this.attempt = extra.attempt ?? null
    this.retryAfterSeconds = extra.retryAfterSeconds ?? null
    this.requestBody = extra.requestBody ?? null
  }

  /** Users read messages, never class names: `String(error)` is the message. */
  override toString(): string { return this.message }

  get unpaired(): boolean { return this.kind === 'unpaired' }
  get disabled(): boolean { return this.kind === 'disabled' }
  get terminalOnly(): boolean { return this.serverKind === 'terminal_auth_required' }
  get requestId(): string | null {
    const body = this.requestBody
    if (typeof body !== 'object' || body === null || !('request_id' in body)) return null
    return typeof body.request_id === 'string' ? body.request_id : null
  }
}

export function isAbort(reason: unknown): boolean {
  return reason instanceof DOMException && reason.name === 'AbortError'
}

/** A message for any thrown value, without internal class names. */
export function errorMessage(reason: unknown, fallback = 'The request could not be completed.'): string {
  return reason instanceof Error && reason.message ? reason.message : fallback
}

function text(value: unknown, name: string): string | null {
  if (typeof value !== 'object' || value === null || !(name in value)) return null
  const found = (value as Record<string, unknown>)[name]
  return typeof found === 'string' ? found : null
}

/** FastAPI reports request validation as a list of `{loc, msg}`. */
function validationMessage(detail: unknown[]): string | null {
  const parts = detail.flatMap(item => {
    const message = text(item, 'msg')
    if (!message) return []
    const location = typeof item === 'object' && item !== null && 'loc' in item && Array.isArray(item.loc)
      ? item.loc.filter(part => part !== 'body').join('.') : ''
    return [location ? `${location}: ${message}` : message]
  })
  return parts.length ? parts.join('; ') : null
}

export async function toApiError(response: Response, requestBody: unknown = null): Promise<ApiError> {
  const body: unknown = await response.json().catch(() => null)
  const detail = typeof body === 'object' && body !== null && 'detail' in body ? body.detail : null
  const code = text(detail, 'code') ?? 'HTTP_ERROR'
  const kind = text(detail, 'kind')
  const retry = Number(response.headers.get('Retry-After'))
  const message = (typeof detail === 'string' ? detail : null)
    ?? text(detail, 'message')
    ?? (Array.isArray(detail) ? validationMessage(detail) : null)
    ?? (code === 'HTTP_ERROR' ? `The server answered with status ${response.status}.` : sentence(code))
  return new ApiError(response.status, code, message, {
    serverKind: kind && SERVER_KINDS.has(kind) ? kind as ServerErrorKind : null,
    confirmationDigest: text(detail, 'confirmation_digest'),
    attempt: text(detail, 'attempt'),
    retryAfterSeconds: Number.isFinite(retry) && retry > 0 ? retry : null,
    requestBody,
  })
}

function sentence(code: string): string {
  const words = code.replaceAll('_', ' ').toLowerCase()
  return words.charAt(0).toUpperCase() + words.slice(1)
}

let csrfToken: string | null = null
/** Held in module memory only. The session provider owns it. */
export function setCsrf(token: string | null): void { csrfToken = token }

const refusals = new Set<() => void>()
/** Called when a route refuses the session. The session itself may still be valid for another project. */
export function onUnpaired(listener: () => void): () => void {
  refusals.add(listener)
  return () => { refusals.delete(listener) }
}

/** Low-level form for the older API modules. New code uses `http.get` and `http.post`. */
export async function send(path: string, init: RequestInit = {}): Promise<Response> {
  const method = (init.method ?? 'GET').toUpperCase()
  const headers = new Headers(init.headers)
  if (method !== 'GET' && method !== 'HEAD') {
    if (!headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
    if (csrfToken && !headers.has('X-Build-CSRF')) headers.set('X-Build-CSRF', csrfToken)
  }
  let response: Response
  try {
    response = await fetch(API_ROOT + path, {
      ...init, method, headers: Object.fromEntries(headers), credentials: 'same-origin', cache: 'no-store',
    })
  } catch (reason) {
    if (isAbort(reason) || init.signal?.aborted) throw reason
    throw new ApiError(null, 'OFFLINE', 'BuildLens did not respond. Check that the local API is running.')
  }
  if (response.ok) return response
  const error = await toApiError(response, method === 'GET' ? null : parsed(init.body))
  if (error.unpaired && !path.startsWith('/build-sessions/')) refusals.forEach(listener => listener())
  throw error
}

function parsed(body: RequestInit['body']): unknown {
  if (typeof body !== 'string') return null
  try { return JSON.parse(body) } catch { return null }
}

export type Query = Record<string, string | number | boolean | null | undefined>
/** Empty values are omitted. Every value is encoded. */
export function withQuery(path: string, query: Query = {}): string {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(query)) {
    if (value !== null && value !== undefined && value !== '') params.set(key, String(value))
  }
  const search = params.toString()
  return search ? `${path}${path.includes('?') ? '&' : '?'}${search}` : path
}

export const http = {
  async get<T>(path: string, options: { signal?: AbortSignal; query?: Query } = {}): Promise<T> {
    return (await send(withQuery(path, options.query), { signal: options.signal })).json() as Promise<T>
  },
  async post<T>(path: string, body: unknown = {}, options: { signal?: AbortSignal; csrf?: string } = {}): Promise<T> {
    const response = await send(path, {
      method: 'POST', body: JSON.stringify(body), signal: options.signal,
      headers: options.csrf ? { 'X-Build-CSRF': options.csrf } : undefined,
    })
    return response.json() as Promise<T>
  },
}

export const segment = encodeURIComponent
