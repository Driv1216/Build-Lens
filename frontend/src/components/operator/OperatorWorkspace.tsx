import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from 'react'
import { Link } from 'react-router'
import { activateSession, currentSession, revokeSession, type OperatorSession } from '../../api/build'
import { ApiError } from '../../api/client'
import { OperatorApiError, type Page } from '../../api/operator'

/**
 * Pairing shell shared by the Milestone G workspaces. The session cookie is HttpOnly; only its
 * CSRF token is held in memory. Children are keyed by project and pairing generation, so every
 * piece of workspace state is discarded on unpairing, expiry or a different project pairing.
 */
export function OperatorWorkspace({ title, eyebrow, intro, children }: {
  title: string; eyebrow: string; intro: ReactNode
  children: (session: OperatorSession, onExpired: () => void) => ReactNode
}) {
  const [session, setSession] = useState<OperatorSession | null>(null)
  const [generation, setGeneration] = useState(0)
  const [checking, setChecking] = useState(true)
  const [pairingUnavailable, setPairingUnavailable] = useState(false)
  const [code, setCode] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const expire = useCallback(() => {
    setSession(null)
    setGeneration(value => value + 1)
    setNotice('The browser pairing expired or was revoked. Workspace data was cleared.')
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    currentSession(controller.signal).then(setSession).catch((reason: unknown) => {
      if (controller.signal.aborted) return
      if (reason instanceof ApiError && reason.code === 'BUILD_DISABLED') setPairingUnavailable(true)
      else if (!(reason instanceof ApiError && [401, 403].includes(reason.status))) {
        setError(reason instanceof Error ? reason.message : 'Unable to reach the BuildLens API.')
      }
    }).finally(() => { if (!controller.signal.aborted) setChecking(false) })
    return () => controller.abort()
  }, [])

  // Clear everything when the pairing lifetime ends, even without a failing request.
  useEffect(() => {
    if (!session) return
    const timer = window.setTimeout(expire, Math.max(1, session.expires_in_seconds) * 1000)
    return () => window.clearTimeout(timer)
  }, [session, expire])

  async function pair(event: FormEvent) {
    event.preventDefault()
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const next = await activateSession(code.trim())
      setGeneration(value => value + 1)
      setSession(next)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Pairing failed')
    } finally {
      setCode('')
      setBusy(false)
    }
  }

  async function unpair() {
    if (!session) return
    setBusy(true)
    setError('')
    try {
      await revokeSession(session.csrf)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Disconnect failed')
    } finally {
      // Clear locally even if the server call failed; the cookie expires independently.
      setSession(null)
      setGeneration(value => value + 1)
      setBusy(false)
    }
  }

  return <main className="shell g-shell">
    <header>
      <nav className="app-nav" aria-label="Workspaces"><Link to="/">Projects</Link> <Link to="/integrations">Integrations</Link> <Link to="/skills">Skills</Link> <Link to="/reviews">Reviews</Link></nav>
      <p className="eyebrow">{eyebrow}</p>
      <h1>{title}</h1>
      <div className="subtitle">{intro}</div>
    </header>
    {error ? <p role="alert" className="error">{error}</p> : null}
    {notice ? <p role="status" className="note">{notice}</p> : null}
    {checking ? <p role="status">Checking operator pairing…</p> : null}
    {!checking && pairingUnavailable ? <section className="card" aria-labelledby="pairing-off">
      <h2 id="pairing-off">Pairing unavailable</h2>
      <p>This server has no feature that permits browser pairing (all Milestone G flags are off and Build is disabled). Enable a flag in the backend settings and restart.</p>
    </section> : null}
    {!checking && !session && !pairingUnavailable ? <section className="card" aria-labelledby="pair-heading">
      <h2 id="pair-heading">Pair this browser with one project</h2>
      <p>Issue a single-use code in your local terminal with <code>buildlens build pair PROJECT</code>. The pairing covers exactly one project; pair again to switch.</p>
      <form onSubmit={pair}>
        <label>Single-use pairing code<input type="password" value={code} required maxLength={128}
          autoComplete="one-time-code" onChange={event => setCode(event.target.value)} /></label>
        <button disabled={busy}>{busy ? 'Pairing…' : 'Pair browser'}</button>
      </form>
    </section> : null}
    {session ? <>
      <section className="card g-pairing" aria-label="Project pairing">
        <div className="section-heading">
          <p>Paired project <code>{session.project}</code></p>
          <button type="button" disabled={busy} onClick={() => void unpair()}>Disconnect browser</button>
        </div>
        <p className="note">Terminal-only decisions are never accepted from this browser. You will see the exact confirmation digest to confirm in a terminal instead.</p>
      </section>
      <div key={session.project + ':' + generation}>{children(session, expire)}</div>
    </> : null}
  </main>
}

/** Explicit rendering of a Milestone G error: unpaired, disabled, terminal-only or uncertain. */
/**
 * Explicit rendering of a Milestone G error: unpaired, disabled, terminal-only or uncertain.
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
    <p className="note">Status {error.status} · code <code>{error.code}</code> · kind <code>{error.kind}</code>{error.retryAfterSeconds ? ` · retry after ${error.retryAfterSeconds}s` : ''}</p>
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
  load: (cursor: string | null) => Promise<Page<Event>>; onExpired: () => void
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
