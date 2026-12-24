import type { ReactNode } from 'react'
import type { UseInfiniteQueryResult } from '@tanstack/react-query'
import { ApiError } from '../../api/http'
import { Button, DataTable, Digest, ErrorNotice, Loading, StatusWord, type Column } from '../../ui'
import './paired.css'

/** The retained record exactly as the server sent it. Closed until asked for. */
export function Raw({ label, value }: { label: string; value: unknown }) {
  return <details className="raw"><summary>{label}</summary>
    <pre tabIndex={0} role="region" aria-label={label}>{typeof value === 'string' ? value : JSON.stringify(value, null, 2)}</pre></details>
}

/** A failed write. A lost answer is reported as unknown, never as a failure. */
export function WriteError({ error, title, cli, action }: { error: unknown; title?: string; cli?: string; action?: ReactNode }) {
  if (!error) return null
  if (error instanceof ApiError) {
    if (error.terminalOnly) return <TerminalConfirmation error={error} cli={cli} />
    if (error.attempt) return <div className="notice notice-warn" role="alert"><p className="notice-title">Delivery is not known.</p>
      <p>The other service may already have received this. Reconcile attempt <code>{error.attempt}</code>. Do not send it again.</p></div>
    if (error.kind === 'offline') return <div className="notice notice-warn" role="alert"><p className="notice-title">Outcome unknown</p>
      <p>The connection was lost before the server answered. The change may have happened. The state on this page was read again.</p></div>
  }
  return <ErrorNotice error={error} title={title} action={action} />
}

/** `cli` may contain `{request}` and `{digest}`, so the terminal confirms the refused request. */
export function TerminalConfirmation({ error, cli }: { error: ApiError; cli?: string }) {
  const digest = error.confirmationDigest
  const command = cli?.replaceAll('{request}', error.requestId ?? 'REQUEST_ID').replaceAll('{digest}', digest ?? 'DIGEST')
  return <div className="notice" role="alert">
    <p className="notice-title">Confirm this in a terminal.</p>
    <p>This decision is not accepted from a browser. Nothing has changed.</p>
    {command ? <p><code>{command}</code></p> : null}
    {digest ? <p className="row">Digest to confirm <Digest value={digest} label="confirmation digest" /></p> : null}
    {error.requestBody ? <Raw label="Exact request that was refused" value={error.requestBody} /> : null}
  </div>
}

/** One cursor-paged list: its loading, failed, empty and loaded states, and the next page. */
export function CursorTable<T>({ query, loading, caption, columns, rowKey, empty, selectedKey, tall }: {
  query: UseInfiniteQueryResult<T[]>; loading: string; caption: string; columns: Column<T>[]
  rowKey: (row: T) => string; empty: ReactNode; selectedKey?: string; tall?: boolean
}) {
  if (!query.data) return query.error ? <ErrorNotice error={query.error} onRetry={() => void query.refetch()} /> : <Loading>{loading}</Loading>
  return <div className="cursor-table">
    {query.error ? <ErrorNotice error={query.error} title="The refresh failed. This is the last loaded version." onRetry={() => void query.refetch()} /> : null}
    {query.data.length ? <DataTable caption={caption} columns={columns} rows={query.data} rowKey={rowKey} empty="" selectedKey={selectedKey} tall={tall} />
      : typeof empty === 'string' ? <p className="muted">{empty}</p> : empty}
    {query.hasNextPage ? <Button variant="quiet" busy={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>Show more</Button> : null}
  </div>
}

type AuditEvent = { id: string; at: string; actor: string; auth_channel: string; action: string; subject_kind: string; decision: string; code: string }

/** Decisions recorded by the server, newest first. */
export function AuditTable({ query, time }: { query: UseInfiniteQueryResult<AuditEvent[]>; time: (iso: string) => string }) {
  return <CursorTable query={query} loading="Loading the audit log…" caption="Recorded decisions, newest first" empty="No decisions recorded yet." rowKey={item => item.id} columns={[
    { id: 'at', header: 'Time', cell: item => time(item.at) },
    { id: 'action', header: 'Action', cell: item => item.action.replaceAll('_', ' ') },
    { id: 'subject', header: 'Subject', cell: item => item.subject_kind.replaceAll('_', ' ') },
    { id: 'decision', header: 'Decision', cell: item => <StatusWord tone={item.decision === 'denied' ? 'fail' : 'none'}>{item.decision}</StatusWord> },
    { id: 'code', header: 'Code', cell: item => <code>{item.code}</code> },
    { id: 'channel', header: 'Through', cell: item => item.auth_channel.replaceAll('_', ' ') },
  ]} />
}
