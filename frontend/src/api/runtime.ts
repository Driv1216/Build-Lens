import { ApiError } from './client'

export type Workflow = {
  id: string; project: string; generation: number; status: string; phase: string
  pending_ref: string; cursor: number; version: string
  spec: { definition: 'investigation' | 'verification_repair'; native_run: string; revision: string; verification: string | null; exploration?: { build_run: string; checkpoint: string; environment: string; job: Record<string, unknown> } | null; repair?: { max_rounds: number; paths: string[]; diagnostic_jobs: string[] } | null }
}

export async function runtimeRequest<T>(project: string, path = '', csrf?: string,
  body?: Record<string, unknown>, signal?: AbortSignal): Promise<T> {
  const response = await fetch(`/api/v1/projects/${encodeURIComponent(project)}/runtime/workflows${path}`, {
    credentials: 'same-origin', signal,
    ...(body ? { method: 'POST', body: JSON.stringify(body) } : {}),
    headers: { 'Content-Type': 'application/json', ...(csrf ? { 'X-Build-CSRF': csrf } : {}) },
  })
  if (!response.ok) {
    const data = await response.json().catch(() => null)
    const code = data?.detail?.code ?? 'RUNTIME_REQUEST_FAILED'
    throw new ApiError(response.status, code, code.replaceAll('_', ' ').toLowerCase())
  }
  return response.json()
}
