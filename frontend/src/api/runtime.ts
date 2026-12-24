import { http, segment } from './http'

export type Workflow = {
  id: string; project: string; generation: number; status: string; phase: string
  pending_ref: string; cursor: number; version: string
  spec: { definition: 'investigation' | 'verification_repair'; native_run: string; revision: string; verification: string | null; exploration?: { build_run: string; checkpoint: string; environment: string; job: Record<string, unknown> } | null; repair?: { max_rounds: number; paths: string[]; diagnostic_jobs: string[] } | null }
}

export async function runtimeRequest<T>(project: string, path = '', csrf?: string,
  body?: Record<string, unknown>, signal?: AbortSignal): Promise<T> {
  const url = `/projects/${segment(project)}/runtime/workflows${path}`
  return body ? http.post<T>(url, body, { signal, csrf }) : http.get<T>(url, { signal })
}
