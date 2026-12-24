import { queryOptions } from '@tanstack/react-query'
import type { OperatorSession } from '../../api/build'
import { http, segment } from '../../api/http'
import { keys } from '../../api/keys'

export type Dependency = { text?: string; code?: string; status?: string; reason?: string; task?: string }
export type StrategyReport = {
  strategy: string
  /** Names everything shown. Approving it approves exactly this. */
  review: string
  generation: number
  /** The recorded approval, or null. It only counts while `binding_current` is true. */
  current: string | null; binding_current?: boolean
  recorded_exceptions: Record<string, string>
  blockers: Record<string, Dependency>
  warnings: unknown[]; invalid: string[]; coverage: string
}
export const reviewPath = (project: string, plan: string, revision: string) => `/projects/${segment(project)}/plans/${segment(plan)}/revisions/${segment(revision)}`
export const reviewKey = (project: string, plan: string, revision: string, ...rest: string[]) => keys.paired(project, 'strategy-review', plan, revision, ...rest)
/** A POST that only reads: it works out what approving this strategy would cover. */
export const strategyReport = (session: OperatorSession, plan: string, revision: string, strategy: string) => queryOptions({
  queryKey: reviewKey(session.project, plan, revision, strategy),
  queryFn: ({ signal }) => http.post<StrategyReport>(`${reviewPath(session.project, plan, revision)}/review`, { strategy }, { signal, csrf: session.csrf }),
})
export const isApproved = (report: StrategyReport | undefined) => Boolean(report?.current && report.binding_current)
