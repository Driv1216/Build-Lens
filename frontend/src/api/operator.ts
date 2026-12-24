import type { OperatorSession } from './build'
import { http, segment, withQuery, type Query } from './http'

/**
 * Requests for the paired workspaces (/integrations, /skills, /reviews). The operator session is
 * an HttpOnly cookie; only its CSRF token lives in memory. Failures are plain ApiErrors: use
 * `error.serverKind`, `error.terminalOnly` and `error.confirmationDigest`.
 */
export { ApiError as OperatorApiError, segment, type ServerErrorKind as OperatorErrorKind } from './http'

export type Page<T> = { items: T[]; cursor: string | null }
export type Json = Record<string, unknown>

type Options = { method?: 'GET' | 'POST'; body?: unknown; signal?: AbortSignal; query?: Query }

export async function operatorRequest<T>(session: OperatorSession, path: string, options: Options = {}): Promise<T> {
  const method = options.method ?? (options.body === undefined ? 'GET' : 'POST')
  const url = withQuery(`/projects/${segment(session.project)}/${path}`, options.query)
  return method === 'GET'
    ? http.get<T>(url, { signal: options.signal })
    : http.post<T>(url, options.body ?? {}, { signal: options.signal, csrf: session.csrf })
}

/** A fresh idempotency key for one user intent. Reuse it only to retry the identical request. */
export function requestId(): string {
  return crypto.randomUUID()
}
