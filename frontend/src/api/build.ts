import { ApiError } from './client'

export type OperatorSession = { project: string; csrf: string; expires_in_seconds: number }
export type BuildTask = {
  id: string; prerequisites: string[]; status: string; checkpoint: string | null
}
export type BuildRun = {
  generation: number; status: string; checkpoint: string; checkpoints: string[]
  active_task: string | null; pending_request: string | null; tasks: BuildTask[]
  used: Record<string, number>
  agent: null | {
    phase: string; stop_reason: string | null; steps: number
    pending: null | {
      request_digest: string; provider: string; model: string; expires: number
      token_reservation: number; body: Record<string, unknown>; settings: Record<string, unknown>
    }
    decision: null | { rationale: string; action: Record<string, unknown> }
    observations: { checkpoint: string; kind: string; payload: Record<string, unknown> }[]
  }
  grant: {
    project: string; run: string; plan: string; revision: string; revision_digest: string
    approval?: string; approval_generation?: number; strategy: string; baseline: string
    scope: { paths: string[]; directories: string[]; protected: string[]; effects: string[] }
    budget: {
      profile: string; work: Record<string, number>
      vm: { vcpus: number; memory_mib: number; writable_disk_mib: number }
    }
  }
}
export type BuildObligation = {
  id: string; property: string; target: string; setup: string; expected: string
  mandatory: boolean; critical: boolean; required_tier: number; outcome: string
}
export type ObligationView = {
  generation: number; checkpoint: string; obligations: BuildObligation[]
}
export type RunView = { state: BuildRun; digest: string; grantDigest: string }

async function response(path: string, init: RequestInit = {}): Promise<Response> {
  const result = await fetch('/api/v1' + path, {
    ...init, credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', ...init.headers },
  })
  if (!result.ok) {
    const body = await result.json().catch(() => null)
    const code = typeof body?.detail?.code === 'string' ? body.detail.code : 'BUILD_REQUEST_FAILED'
    throw new ApiError(result.status, code, code.replaceAll('_', ' ').toLowerCase())
  }
  return result
}

export async function currentSession(signal?: AbortSignal): Promise<OperatorSession> {
  return (await response('/build-sessions/current', { signal })).json()
}

export async function activateSession(code: string): Promise<OperatorSession> {
  return (await response('/build-sessions/activate', {
    method: 'POST', body: JSON.stringify({ code }),
  })).json()
}

export async function revokeSession(csrf: string): Promise<void> {
  await response('/build-sessions/revoke', {
    method: 'POST', headers: { 'X-Build-CSRF': csrf }, body: '{}',
  })
}

function runPath(project: string, run: string) {
  return `/projects/${encodeURIComponent(project)}/builds/${encodeURIComponent(run)}`
}

export async function buildRequest<T>(
  project: string, run: string, path: string, csrf: string, body?: Record<string, unknown>,
): Promise<T> {
  return (await response(runPath(project, run) + (path ? '/' + path : ''), body ? {
    method: 'POST', headers: { 'X-Build-CSRF': csrf }, body: JSON.stringify(body),
  } : {})).json()
}

export async function getRun(project: string, run: string, signal?: AbortSignal): Promise<RunView> {
  const result = await response(runPath(project, run), { signal })
  return {
    state: await result.json(), digest: (result.headers.get('ETag') ?? '').replaceAll('"', ''),
    grantDigest: result.headers.get('X-Build-Grant-Digest') ?? '',
  }
}

export async function getObligations(
  project: string, run: string, signal?: AbortSignal,
): Promise<ObligationView> {
  return (await response(runPath(project, run) + '/obligations', { signal })).json()
}

export async function transition(
  project: string, run: string, action: string, generation: number,
  csrf: string, details: Record<string, unknown> = {},
): Promise<void> {
  await response(runPath(project, run) + '/' + action, {
    method: 'POST', headers: { 'X-Build-CSRF': csrf },
    body: JSON.stringify({ generation, request: crypto.randomUUID(), ...details }),
  })
}

export async function operatorRequest<T>(
  session: OperatorSession, path: string, body?: object, signal?: AbortSignal,
): Promise<T> {
  const url = '/projects/' + encodeURIComponent(session.project) + '/' + path
  return (await response(url, body ? {
    signal, method: 'POST', headers: { 'X-Build-CSRF': session.csrf }, body: JSON.stringify(body),
  } : { signal })).json()
}
