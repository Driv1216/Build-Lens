import { useContext, type ReactNode } from 'react'
import type { UseQueryResult } from '@tanstack/react-query'
import { ApiError, errorMessage } from '../api/http'
import { SessionContext } from '../session/context'
import { Button } from './Button'
import { announce } from './announce'

/**
 * One failure: the server's message, what can be done, and a code to copy. An unpaired failure
 * offers pairing, because no page may assume its routes are public.
 */
export function ErrorNotice({ error, title, onRetry, action }: { error: unknown; title?: string; onRetry?: () => void; action?: ReactNode }) {
  const session = useContext(SessionContext)
  const api = error instanceof ApiError ? error : null
  const pairing = api?.unpaired && session && session.state.status !== 'disabled'
  return <div className={`notice ${api?.kind === 'prerequisite' || api?.disabled ? 'notice-warn' : 'notice-fail'}`} role="alert">
    {title ? <p className="notice-title">{title}</p> : null}
    <p>{errorMessage(error)}</p>
    {api?.disabled ? <p>This feature is turned off on the server. Nothing was changed.</p> : null}
    <div className="row">
      {pairing ? <Button onClick={session.openPairing}>Pair this browser</Button> : null}
      {onRetry ? <Button onClick={onRetry}>Try again</Button> : null}
      {action}
      {api ? <CopyCode code={api.code} /> : null}
    </div>
  </div>
}

function CopyCode({ code }: { code: string }) {
  return <Button variant="quiet" onClick={() => {
    void navigator.clipboard.writeText(code).then(() => announce('Copied the error code.'), () => announce('The code could not be copied.'))
  }} aria-label={`Copy error code ${code}`}><code>{code}</code></Button>
}

export function Loading({ children }: { children: ReactNode }) {
  return <p role="status" className="muted">{children}</p>
}

/** Nothing here, why, and what to do about it. */
export function EmptyState({ title, children, action }: { title: string; children?: ReactNode; action?: ReactNode }) {
  return <div className="empty"><p className="notice-title">{title}</p>{children ? <div className="muted">{children}</div> : null}{action}</div>
}

/**
 * The states of one query: loading, failed, empty, and data. When a refresh fails, the last loaded
 * data stays visible and is labelled as such.
 */
export function AsyncView<T>({ query, loading, errorTitle, empty, children }: {
  query: Pick<UseQueryResult<T>, 'data' | 'error' | 'isPending' | 'refetch'>
  /** Name what is loading, for example "Loading entities…". */
  loading: string; errorTitle?: string
  empty?: { when: (data: T) => boolean; view: ReactNode }
  children: (data: T) => ReactNode
}) {
  const retry = () => { void query.refetch() }
  if (query.data === undefined) {
    if (query.error) return <ErrorNotice error={query.error} title={errorTitle} onRetry={retry} />
    return <Loading>{loading}</Loading>
  }
  return <>
    {query.error ? <ErrorNotice error={query.error} title="The refresh failed. This is the last loaded version." onRetry={retry} /> : null}
    {empty?.when(query.data) ? empty.view : children(query.data)}
  </>
}
