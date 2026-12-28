/**
 * A stand-in for the API, shared by the unit tests (as `fetch`) and the smoke suite (as a
 * Playwright route). It answers only listed routes: an unlisted one is recorded in `unknown` and
 * answered with 404, so a page cannot quietly depend on something no test described.
 */
import * as data from './data'

export type StubRequest = { method: string; path: string; query: URLSearchParams; params: Record<string, string>; body: unknown; headers: Record<string, string> }
export type StubReply = { status: number; body: unknown; headers?: Record<string, string> }
type Handler = (request: StubRequest) => unknown
/** Keys are `METHOD /path/:name`. A value is the 200 body, a `reply(...)`, or a function giving either. */
export type StubRoutes = Record<string, unknown | Handler>

const REPLY = Symbol('reply')
export const reply = (status: number, body: unknown, headers?: Record<string, string>): StubReply => Object.assign({ status, body, headers }, { [REPLY]: true })
export const refuse = (status: number, code: string, extra: Record<string, unknown> = {}): StubReply =>
  reply(status, { detail: { code, message: `${code} (stub)`, ...extra } })
const isReply = (value: unknown): value is StubReply => typeof value === 'object' && value !== null && REPLY in value

const SNAPSHOT = '/projects/:project/snapshots/:snapshot'
export const defaultRoutes: StubRoutes = {
  'GET /projects': [data.project, data.otherProject],
  'GET /projects/:project/snapshots/latest': data.snapshot,
  'GET /projects/:project/snapshots': { items: [data.snapshotSummary, data.earlierSummary], next_cursor: null },
  [`GET ${SNAPSHOT}`]: ({ params }: StubRequest) => params.snapshot === data.snapshot.id ? data.snapshot : params.snapshot === data.earlier.id ? data.earlier : refuse(404, 'SNAPSHOT_NOT_FOUND'),
  'GET /projects/:project/chats': [data.chatSummary],
  'GET /projects/:project/chats/:chat': ({ params }: StubRequest) => params.chat === data.CHAT ? data.chat : refuse(404, 'CHAT_NOT_FOUND'),
  'GET /projects/:project/pipeline': data.ledger,
  'GET /build-sessions/current': refuse(401, 'BUILD_OPERATOR_REQUIRED'),
  [`GET ${SNAPSHOT}/semantic/catalog`]: data.catalogStatus,
  [`GET ${SNAPSHOT}/semantic/entities`]: data.entities,
  [`GET ${SNAPSHOT}/semantic/entities/:entity`]: data.entity,
  [`GET ${SNAPSHOT}/semantic/entities/:entity/interpretation`]: { entity_key: data.ENTITY, state: 'absent', stale_reasons: [], mode: null, reused_from_profile: null, interpretation: null },
  'GET /semantic-generation': refuse(503, 'SEMANTIC_GENERATION_DISABLED', { message: 'Set BUILDLENS_SEMANTIC_GENERATION_ENABLED to use it.' }),
  'GET /generation': data.generationStatus,
  'GET /reranker': data.reranker,
  [`GET ${SNAPSHOT}/embeddings`]: data.embeddings,
  [`GET ${SNAPSHOT}/embeddings/runs`]: { items: [], total: 0, limit: 20, offset: 0 },
  [`POST ${SNAPSHOT}/ask`]: data.askResponse,
  [`POST ${SNAPSHOT}/search`]: data.searchResponse,
  [`GET ${SNAPSHOT}/architecture`]: data.architectureStatus,
  [`GET ${SNAPSHOT}/architecture/overview`]: data.archOverview,
  [`GET ${SNAPSHOT}/architecture/tree`]: data.archTree,
  [`GET ${SNAPSHOT}/architecture/node`]: data.archDetail,
  [`GET ${SNAPSHOT}/architecture/dependencies`]: data.archDependencies,
  [`GET ${SNAPSHOT}/architecture/matrix`]: data.archMatrix,
  [`GET ${SNAPSHOT}/architecture/neighbourhood`]: data.archNear,
  [`GET ${SNAPSHOT}/architecture/cycles`]: data.archCycles,
  [`GET ${SNAPSHOT}/architecture/diagnostics`]: data.archFindings,
  [`GET ${SNAPSHOT}/architecture/evidence/:digest`]: ({ params }: StubRequest) => ({ run_id: 'run-arch', digest: params.digest, kind: 'import_statements', source_refs: [], derived: {}, rendered_text: 'app/orders/service.py imports module:app/orders/models.py: 2 name(s) in 1 statement(s), class unconditional', verification: 'verified', label: '' }),
  [`GET ${SNAPSHOT}/architecture/api`]: data.archApi,
  [`GET ${SNAPSHOT}/architecture/views/:name`]: ({ params }: StubRequest) => data.archViews[params.name as keyof typeof data.archViews] ?? refuse(404, 'NOT_FOUND'),
  [`GET ${SNAPSHOT}/architecture/rule-results`]: data.archRules,
  [`GET ${SNAPSHOT}/flow`]: data.flowStatus,
  [`GET ${SNAPSHOT}/flow/entries`]: data.flowEntries,
  [`GET ${SNAPSHOT}/flow/trace`]: data.trace,
  'GET /projects/:project/impact/analyses': data.impactHistory,
  'POST /projects/:project/impact/analyses': data.impactReport,
  'GET /projects/:project/impact/analyses/:report': ({ query }: StubRequest) => query.get('verify') ? data.impactCheck : data.impactReport,
  'GET /lab/status': data.labStatus,
  'GET /lab/experiments': data.labExperiments,
  'GET /lab/indexes': data.labIndexes,
  'GET /lab/indexes/:index': data.labManifest,
  'GET /lab/indexes/:index/boundaries': data.labCuts,
  'GET /lab/runs': data.labRuns,
  'GET /lab/runs/:run/files/:file': ({ params }: StubRequest) => params.file === 'scores.json' ? data.labScores : params.file === 'loader-diff.json' ? data.labLoaders : params.file === 'summary.md' ? { markdown: '# Run' } : { run_id: params.run },
  'GET /lab/runs/:run/cases': { cases: ['identifier-01.lc-window', 'identifier-01.native'] },
  'GET /lab/runs/:run/cases/:case': data.labCase,
  'POST /lab/loader-diff': data.labLoaders,
  [`POST ${SNAPSHOT}/lab/probe`]: data.labProbe,
  'GET /projects/:project/investigations': [{ id: data.investigation.id, question: data.investigation.intent.question, status: 'completed', checkpoint: 9 }],
  'GET /projects/:project/investigations/:run': data.investigation,
  'GET /projects/:project/investigations/:run/report': data.investigationReport,
  'GET /projects/:project/plans': [data.planSummary],
  'GET /projects/:project/plans/:plan': data.plan,
  'GET /projects/:project/plans/:plan/revisions': data.planRevisions,
  'GET /projects/:project/plans/:plan/revisions/:revision': data.retained,
  [`GET ${SNAPSHOT}/tools/receipts/:receipt`]: data.receipt,
  [`GET ${SNAPSHOT}/processing/chunks/:chunk`]: ({ params }: StubRequest) => ({ id: params.chunk, run_id: 'run-processing', stable_key: 'k', ordinal: 0, kind: 'method', locator: 'app/orders/service.py', content_hash: '9'.repeat(64), span: { start_line: 41, end_line: 44 }, content: 'def create_order(self, order):\n    row = Order(**order.dict())\n    self.session.add(row)\n    return row\n' }),
  'GET /projects/:project/builds': { items: [{ id: data.RUN, plan: data.PLAN, revision: data.buildRun.grant.revision, generation: 2, status: 'approval_required', created_at: '2026-01-03T12:00:00Z' }], cursor: null },
  'GET /projects/:project/builds/:run/next-actions': { generation: 2, status: 'approval_required', confirmation: 'b'.repeat(64), actions: [{ action: 'approve', path: 'approve', reason: 'Review the files and limits first.' }] },
  'GET /projects/:project/builds/:run/verifications': { items: [], cursor: null },
  'GET /projects/:project/builds/:run': reply(200, data.buildRun, { ETag: `"${'b'.repeat(64)}"`, 'X-Build-Grant-Digest': 'c'.repeat(64) }),
  'GET /projects/:project/builds/:run/obligations': data.obligations,
  'GET /projects/:project/runtime/workflows': [],
}
export const paired = { 'GET /build-sessions/current': data.session }

export class StubServer {
  readonly calls: StubRequest[] = []
  readonly unknown: string[] = []
  private readonly routes: [string, RegExp, string[], unknown][] = []

  constructor(routes: StubRoutes = {}) { this.set({ ...defaultRoutes, ...routes }) }

  /** Later definitions of the same key win. */
  set(routes: StubRoutes): void {
    for (const [key, value] of Object.entries(routes)) {
      const names = [...key.matchAll(/:(\w+)/g)].map(match => match[1])
      const pattern = new RegExp(`^${key.replace(/[.*+?^${}()|[\]\\]/g, '\\$&').replace(/:\w+/g, '([^/]+)')}$`)
      const at = this.routes.findIndex(route => route[0] === key)
      if (at >= 0) this.routes[at] = [key, pattern, names, value]
      else this.routes.push([key, pattern, names, value])
    }
  }

  called(method: string, path: string | RegExp): StubRequest[] {
    return this.calls.filter(call => call.method === method && (typeof path === 'string' ? call.path === path : path.test(call.path)))
  }

  async answer(method: string, url: string, body: string | null = null, headers: Record<string, string> = {}): Promise<StubReply> {
    const { pathname, searchParams } = new URL(url, 'http://stub')
    const path = pathname.replace(/^\/api\/v1/, '')
    // Literal segments beat placeholders, as in the real router's registration order.
    const found = this.routes.filter(route => route[1].test(`${method} ${path}`)).sort((a, b) => a[2].length - b[2].length)[0]
    const values = found?.[1].exec(`${method} ${path}`)?.slice(1) ?? []
    const params = Object.fromEntries((found?.[2] ?? []).map((name, index) => [name, decodeURIComponent(values[index])]))
    const request: StubRequest = { method, path, query: searchParams, params, body: body ? JSON.parse(body) : null, headers }
    this.calls.push(request)
    if (!found) { this.unknown.push(`${method} ${path}`); return reply(404, { detail: 'Not Found' }) }
    const value: unknown = typeof found[3] === 'function' ? await (found[3] as Handler)(request) : found[3]
    return isReply(value) ? value : reply(200, value)
  }

  /** For `vi.stubGlobal('fetch', server.fetch)`. Honours the abort signal. */
  fetch = async (input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> => {
    const aborted = new Promise<never>((_resolve, reject) => {
      const stop = () => reject(new DOMException('Aborted', 'AbortError'))
      if (init.signal?.aborted) stop()
      else init.signal?.addEventListener('abort', stop)
    })
    const headers = Object.fromEntries(new Headers(init.headers))
    const answer = await Promise.race([this.answer(init.method ?? 'GET', String(input), typeof init.body === 'string' ? init.body : null, headers), aborted])
    return new Response(JSON.stringify(answer.body), { status: answer.status, headers: { 'Content-Type': 'application/json', ...answer.headers } })
  }
}
