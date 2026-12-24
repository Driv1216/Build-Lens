import { useCallback, useState, type ReactNode } from 'react'
import type { OperatorSession } from '../../api/build'
import { OperatorApiError, type Page as EventPage } from '../../api/operator'
import { SessionGate } from '../../session/SessionGate'
import { Page } from '../../shell/Page'
import '../../legacy/operator.css'

/**
 * Frame of the integrations, skills and reviews workspaces. The gate keys its children by project
 * and pairing, so workspace state is discarded on disconnect, expiry or another pairing.
 */
export function OperatorWorkspace({ title, intro, children }: {
  title: string; intro: ReactNode
  children: (session: OperatorSession, onExpired: () => void) => ReactNode
}) {
  return <Page title={title} description={intro} className="g-shell">
    <SessionGate>{(session, recheck) => <>
      <p className="note">Terminal-only decisions are never accepted from this browser. You will see the exact digest to confirm in a terminal instead.</p>
      {children(session, recheck)}
    </>}</SessionGate>
  </Page>
}

/**
 * Explicit rendering of a paired-workspace error: unpaired, disabled, terminal-only or uncertain.
 * ``cli`` is a terminal command template; ``{request}`` and ``{digest}`` are filled from the
 * refused request so the terminal confirms the identical request.
 */
export function OperatorError({ error, cli }: { error: unknown; cli?: string }) {
  if (!error) return null
  if (!(error instanceof OperatorApiError)) {
    return <p role="alert" className="error">{error instanceof Error ? error.message : 'Request failed'}</p>
  }
  if (error.disabled) {
    return <p role="status" className="g-callout g-muted"><strong>Disabled on this server</strong> (<code>{error.code}</code>). Nothing was sent.</p>
  }
  if (error.unpaired) {
    return <p role="alert" className="error">Pairing expired or missing (<code>{error.code}</code>). Pair again.</p>
  }
  if (error.terminalOnly) {
    return <TerminalConfirmation error={error} cli={cli} />
  }
  return <div role="alert" className="g-callout g-danger">
    <p><strong>{error.message}</strong></p>
    <p className="note">Status {error.status} · code <code>{error.code}</code>{error.serverKind ? <> · kind <code>{error.serverKind}</code></> : null}{error.retryAfterSeconds ? ` · retry after ${error.retryAfterSeconds}s` : ''}</p>
    {error.attempt ? <p>Delivery may already have happened. Attempt <code>{error.attempt}</code> must be reconciled; do not resubmit.</p> : null}
  </div>
}

export function TerminalConfirmation({ error, cli }: { error: OperatorApiError; cli?: string }) {
  const digest = error.confirmationDigest
  const command = cli?.replaceAll('{request}', error.requestId ?? 'REQUEST_ID').replaceAll('{digest}', digest ?? 'DIGEST')
  return <div role="alert" className="g-callout g-terminal">
    <p><strong>Terminal confirmation required.</strong> This decision is terminal-only (<code>{error.code}</code>). The browser request was refused and nothing changed.</p>
    {digest ? <p>Confirmation digest <code className="g-digest">{digest}</code></p> : <p>No confirmation digest was returned.</p>}
    {error.requestId ? <p>Request ID <code>{error.requestId}</code></p> : null}
    {command ? <p className="note">In a terminal, run <code className="g-command">{command}</code>. There is no blanket <code>--yes</code>.</p> : null}
    <details><summary>Exact refused request body</summary><pre className="g-pre">{JSON.stringify(error.requestBody, null, 2)}</pre></details>
  </div>
}

export function Badge({ tone, children }: { tone: 'ok' | 'warn' | 'danger' | 'muted'; children: ReactNode }) {
  return <span className={'g-badge g-' + tone}>{children}</span>
}

type Event = { id: string; at: string; actor: string; auth_channel: string; action: string; subject_kind: string; decision: string; code: string }

/** Paged, read-only audit viewer. */
export function AuditLog({ load, onExpired }: {
  load: (cursor: string | null) => Promise<EventPage<Event>>; onExpired: () => void
}) {
  const [items, setItems] = useState<Event[]>([])
  const [cursor, setCursor] = useState<string | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [busy, setBusy] = useState(false)
  const [loaded, setLoaded] = useState(false)

  const fetchPage = useCallback(async (next: string | null) => {
    setBusy(true)
    setError(null)
    try {
      const page = await load(next)
      setItems(current => next ? [...current, ...page.items] : page.items)
      setCursor(page.cursor)
    } catch (reason) {
      if (reason instanceof OperatorApiError && reason.unpaired) onExpired()
      else setError(reason)
    } finally { setBusy(false) }
  }, [load, onExpired])

  return <section className="card" aria-labelledby="audit-heading">
    <div className="section-heading"><h2 id="audit-heading">Audit log</h2>
      <button type="button" disabled={busy} onClick={() => { setLoaded(true); void fetchPage(null) }}>{loaded ? 'Refresh' : 'Load audit log'}</button></div>
    <OperatorError error={error} />
    {loaded && !busy && !error && items.length === 0 ? <p>No audit events recorded.</p> : null}
    {items.length ? <div className="inventory-scroll"><table className="g-table">
      <thead><tr><th scope="col">At</th><th scope="col">Action</th><th scope="col">Subject</th><th scope="col">Decision</th><th scope="col">Code</th><th scope="col">Channel</th></tr></thead>
      <tbody>{items.map(item => <tr key={item.id}>
        <td>{new Date(item.at).toLocaleString()}</td><td>{item.action}</td><td>{item.subject_kind}</td>
        <td><Badge tone={item.decision === 'denied' ? 'danger' : item.decision === 'allowed' ? 'ok' : 'muted'}>{item.decision}</Badge></td>
        <td><code>{item.code}</code></td><td>{item.auth_channel}</td></tr>)}</tbody>
    </table></div> : null}
    {cursor ? <button type="button" disabled={busy} onClick={() => void fetchPage(cursor)}>Load more</button> : null}
  </section>
}
