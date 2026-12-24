import type { ReactNode } from 'react'
import type { UseQueryResult } from '@tanstack/react-query'
import { Link } from 'react-router'
import { ApiError, errorMessage } from '../../api/http'
import { useProject } from '../../project/context'
import { pageHref } from '../../routes'
import { AsyncView, EmptyState, ErrorNotice } from '../../ui'
import { CodeList } from './Codes'

/** Codes for "this has not been built, or was built from older input". Not a failure. */
const NOT_BUILT = /_(REQUIRED|STALE|NOT_READY|NOT_PREPARED)$/

/** A stage that is missing or out of date, with the way to build it. */
export function NeedsBuild({ stale, title, children }: { stale: boolean; title: string; children?: ReactNode }) {
  const { projectId, pinned, snapshotId } = useProject()
  return <EmptyState title={title}
    action={<Link to={pageHref(projectId, 'home', { snapshot: pinned ? snapshotId : null })}>{stale ? 'Rebuild it from Readiness' : 'Build it from Readiness'}</Link>}>{children}</EmptyState>
}

export function ReadError({ error, title, onRetry }: { error: unknown; title?: string; onRetry?: () => void }) {
  if (error instanceof ApiError && !error.unpaired && NOT_BUILT.test(error.code)) {
    const stale = error.code.endsWith('_STALE')
    return <NeedsBuild stale={stale} title={title ?? (stale ? 'This is out of date.' : 'This has not been built yet.')}>
      <p>{errorMessage(error)} Nothing is shown, because old evidence would describe a different state of the code.</p>
    </NeedsBuild>
  }
  return <ErrorNotice error={error} title={title} onRetry={onRetry} />
}

/** `AsyncView` for analysis results: a missing or stale stage leads to Readiness. */
export function ReadView<T>(props: {
  query: Pick<UseQueryResult<T>, 'data' | 'error' | 'isPending' | 'refetch'>
  loading: string; errorTitle?: string
  empty?: { when: (data: T) => boolean; view: ReactNode }
  children: (data: T) => ReactNode
}) {
  const { query, errorTitle } = props
  if (query.data === undefined && query.error) {
    return <ReadError error={query.error} title={errorTitle} onRetry={() => { void query.refetch() }} />
  }
  return <AsyncView {...props} />
}

/** Shown above results that come from a run whose inputs have changed. */
export function HistoricalNotice({ reasons }: { reasons: readonly string[] }) {
  if (!reasons.length) return null
  return <div className="notice notice-warn"><p className="notice-title">These results describe an older run.</p><CodeList codes={reasons} /></div>
}
