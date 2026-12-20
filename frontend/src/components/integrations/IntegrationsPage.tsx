import { useCallback, useState, type FormEvent } from 'react'
import type { OperatorSession } from '../../api/build'
import {
  integrations, PROVIDERS, type Attempt, type Catalog, type Connection, type Preview, type Provider,
} from '../../api/integrations'
import type { Json } from '../../api/operator'
import { AuditLog, Badge, OperatorError, OperatorWorkspace } from '../operator/OperatorWorkspace'
import { shortDigest, useAction, useOperatorLoad } from '../operator/hooks'

/** Stage 35 governed connections workspace (/integrations). */
export default function IntegrationsPage() {
  return <OperatorWorkspace eyebrow="Milestone G · Stage 35" title="Integrations"
    intro={<>Governed, project-scoped connections to GitHub, GitHub Actions, Jira, Confluence, Grafana Cloud (read-only) and Google Cloud (read-only). Grants, catalog trust and CI approvals are terminal-only; this browser can preview and approve exact digests only.</>}>
    {(session, expire) => <Workspace session={session} onExpired={expire} />}
  </OperatorWorkspace>
}

function Workspace({ session, onExpired }: { session: OperatorSession; onExpired: () => void }) {
  const status = useOperatorLoad(useCallback((signal: AbortSignal) => integrations.status(session, signal), [session]), onExpired)
  const [selected, setSelected] = useState<Connection | null>(null)
  const auditLoad = useCallback((cursor: string | null) => integrations.audit(session, cursor), [session])
  if (status.loading) return <p role="status">Loading integration status…</p>
  if (status.error) return <OperatorError error={status.error} />
  const s = status.data
  if (!s) return null
  return <>
    <section className="card" aria-labelledby="int-status">
      <h2 id="int-status">Server status</h2>
      <div className="g-badges">
        <Badge tone={s.connections_enabled ? 'ok' : 'muted'}>connections {s.connections_enabled ? 'enabled' : 'disabled'}</Badge>
        <Badge tone={s.writes_enabled ? 'warn' : 'muted'}>writes {s.writes_enabled ? 'enabled' : 'disabled'}</Badge>
        <Badge tone={s.ci_enabled ? 'warn' : 'muted'}>CI {s.ci_enabled ? 'enabled' : 'disabled'}</Badge>
        <Badge tone={s.review_publication_enabled ? 'warn' : 'muted'}>review publication {s.review_publication_enabled ? 'enabled' : 'disabled'}</Badge>
        <Badge tone={s.secret_store_available ? 'ok' : 'danger'}>secret store {s.secret_store} {s.secret_store_available ? 'available' : 'unavailable'}</Badge>
      </div>
      <p className="note">Permits minted {s.permits.minted} · redeemed {s.permits.redeemed} · refused {s.permits.refused}. Operator trust: <code>{s.operator_trust}</code>.</p>
    </section>
    {s.connections_enabled ? <>
      <Connections session={session} onExpired={onExpired} selected={selected} onSelect={setSelected} />
      {selected ? <CatalogPanel key={selected.id} session={session} connection={selected} onExpired={onExpired} /> : null}
      <PreviewPanel session={session} onExpired={onExpired} connection={selected} />
      <Attempts session={session} onExpired={onExpired} />
      <CIProfiles session={session} onExpired={onExpired} />
    </> : <p role="status" className="g-callout g-muted">External connections are disabled (<code>external_connections_enabled</code> is off). Recovery reads are available from the terminal.</p>}
    <AuditLog onExpired={onExpired} load={auditLoad} />
  </>
}

function Connections({ session, onExpired, selected, onSelect }: {
  session: OperatorSession; onExpired: () => void; selected: Connection | null; onSelect: (c: Connection | null) => void
}) {
  const list = useOperatorLoad(useCallback((signal: AbortSignal) => integrations.connections(session, null, signal), [session]), onExpired)
  const action = useAction(onExpired)
  const [provider, setProvider] = useState<Provider>('github')
  const [origin, setOrigin] = useState('')
  const [resource, setResource] = useState('')
  const [tenant, setTenant] = useState('')
  const [scopes, setScopes] = useState('')
  const [result, setResult] = useState('')

  async function create(event: FormEvent) {
    event.preventDefault()
    setResult('')
    const done = await action.run(() => integrations.createConnection(session, {
      provider, origin: origin.trim(), resource: resource.trim(), tenant: tenant.trim(),
      scopes: scopes.split(/[\s,]+/).filter(Boolean),
    }))
    if (done) { setResult('Connection created.'); list.reload() }
  }

  async function revoke(item: Connection) {
    const done = await action.run(() => integrations.revoke(session, item.id, item.revision))
    if (done) { setResult(`Connection ${item.id} revoked (remote revocation: ${done.remote_revocation}).`); list.reload(); if (selected?.id === item.id) onSelect(null) }
  }

  async function discover(item: Connection) {
    const done = await action.run(() => integrations.discover(session, item.id, item.revision))
    if (done) { setResult('Catalog discovery recorded. New or changed entries are quarantined until a terminal review.'); onSelect({ ...item }) }
  }

  const items = list.data?.items ?? []
  return <section className="card" aria-labelledby="int-connections">
    <div className="section-heading"><h2 id="int-connections">Connections</h2>
      <button type="button" onClick={list.reload} disabled={list.loading}>Refresh</button></div>
    {list.loading ? <p role="status">Loading connections…</p> : null}
    <OperatorError error={list.error} />
    {!list.loading && !list.error && items.length === 0 ? <p>No connections for this project.</p> : null}
    {items.length ? <div className="inventory-scroll"><table className="g-table">
      <thead><tr><th scope="col">Provider</th><th scope="col">Tenant / resource</th><th scope="col">Status</th><th scope="col">Grant</th><th scope="col">Actions</th></tr></thead>
      <tbody>{items.map(item => <tr key={item.id} aria-selected={selected?.id === item.id}>
        <td>{item.provider} <span className="note">({item.protocol})</span></td>
        <td><code>{item.tenant}</code> · {item.resource}</td>
        <td><Badge tone={item.status === 'active' ? 'ok' : item.status === 'revoked' ? 'muted' : 'warn'}>{item.status}</Badge>
          {item.remote_revocation === 'unconfirmed' ? <> <Badge tone="danger">remote revocation unconfirmed</Badge></> : null}</td>
        <td>gen {item.grant_generation} · rev {item.revision}</td>
        <td className="g-actions">
          <button type="button" onClick={() => onSelect(item)}>Catalog</button>
          {item.status === 'active' ? <button type="button" disabled={action.busy} onClick={() => void discover(item)}>Discover</button> : null}
          {item.status !== 'revoked' ? <button type="button" disabled={action.busy} onClick={() => void revoke(item)}>Revoke</button> : null}
        </td></tr>)}</tbody>
    </table></div> : null}
    {result ? <p role="status">{result}</p> : null}
    <OperatorError error={action.error} cli={`buildlens integrations connect ${session.project} request.json --confirm-digest {digest}`} />
    <details>
      <summary>Request a new connection (terminal confirmation required)</summary>
      <form className="g-form" onSubmit={create}>
        <label>Provider<select value={provider} onChange={event => setProvider(event.target.value as Provider)}>
          {PROVIDERS.map(item => <option key={item} value={item}>{item}</option>)}</select></label>
        <label>Origin<input value={origin} onChange={event => setOrigin(event.target.value)} required maxLength={300} placeholder="https://api.github.com" /></label>
        <label>Resource<input value={resource} onChange={event => setResource(event.target.value)} required maxLength={200} /></label>
        <label>Tenant<input value={tenant} onChange={event => setTenant(event.target.value)} required maxLength={200} /></label>
        <label>Scopes<input value={scopes} onChange={event => setScopes(event.target.value)} placeholder="space or comma separated" /></label>
        <button disabled={action.busy}>Request connection</button>
      </form>
      <p className="note">Credentials are never entered in the browser. Store them with <code>buildlens integrations store-secret</code> and connect from the terminal.</p>
    </details>
  </section>
}

function CatalogPanel({ session, connection, onExpired }: { session: OperatorSession; connection: Connection; onExpired: () => void }) {
  const catalog = useOperatorLoad<Catalog>(useCallback(() => integrations.catalog(session, connection.id), [session, connection.id]), onExpired)
  const action = useAction(onExpired)
  const entries = catalog.data?.entries ?? []

  async function decide(decision: 'approved' | 'rejected') {
    await action.run(() => integrations.reviewCatalog(session, connection.id, connection.revision,
      entries.filter(item => item.review_status === 'quarantined').map(item => ({ entry: item.id, entry_digest: item.entry_digest, decision }))))
  }

  return <section className="card" aria-labelledby="int-catalog">
    <h2 id="int-catalog">Catalog · {connection.provider} <code>{connection.tenant}</code></h2>
    <p className="note">Catalog text is untrusted. Annotations and server labels never reduce risk; new or changed entries stay quarantined until a terminal review of the exact digest.</p>
    {catalog.loading ? <p role="status">Loading catalog…</p> : null}
    <OperatorError error={catalog.error} />
    {!catalog.loading && !catalog.error && entries.length === 0 ? <p>No catalog entries discovered (REST-only providers use curated operations).</p> : null}
    {entries.length ? <div className="inventory-scroll"><table className="g-table">
      <thead><tr><th scope="col">Kind</th><th scope="col">Name</th><th scope="col">Mapped operation</th><th scope="col">Review</th><th scope="col">Reasons</th><th scope="col">Digest</th></tr></thead>
      <tbody>{entries.map(item => <tr key={item.id}>
        <td>{item.kind}</td><td><code>{item.name}</code></td><td>{item.mapped_operation ?? '—'}</td>
        <td><Badge tone={item.review_status === 'approved' ? 'ok' : item.review_status === 'rejected' ? 'danger' : 'warn'}>{item.review_status}</Badge>{!item.fresh ? <> <Badge tone="muted">stale</Badge></> : null}</td>
        <td>{[...item.quarantine_reasons, ...item.blockers].join(', ') || '—'}</td>
        <td><code title={item.entry_digest}>{shortDigest(item.entry_digest)}</code></td></tr>)}</tbody>
    </table></div> : null}
    {entries.some(item => item.review_status === 'quarantined') ? <div className="g-actions">
      <button type="button" disabled={action.busy} onClick={() => void decide('approved')}>Request approval of quarantined entries</button>
      <button type="button" disabled={action.busy} onClick={() => void decide('rejected')}>Request rejection</button>
    </div> : null}
    <OperatorError error={action.error} cli={`buildlens integrations review-catalog ${session.project} ${connection.id} request.json --confirm-digest {digest}`} />
  </section>
}

function PreviewPanel({ session, onExpired, connection }: { session: OperatorSession; onExpired: () => void; connection: Connection | null }) {
  const profiles = useOperatorLoad(useCallback((signal: AbortSignal) => integrations.profiles(session, signal), [session]), onExpired)
  const action = useAction(onExpired)
  const [operation, setOperation] = useState('')
  const [args, setArgs] = useState('{}')
  const [preview, setPreview] = useState<Preview | null>(null)
  const [approval, setApproval] = useState<Json | null>(null)
  const [parseError, setParseError] = useState('')
  const operations = profiles.data?.find(item => item.provider === connection?.provider)?.operations ?? []

  async function create(event: FormEvent) {
    event.preventDefault()
    if (!connection) return
    let parsed: Json
    try {
      const value: unknown = JSON.parse(args)
      if (typeof value !== 'object' || value === null || Array.isArray(value)) throw new Error('not an object')
      parsed = value as Json
    } catch { setParseError('Arguments must be a JSON object.'); return }
    setParseError('')
    setApproval(null)
    const result = await action.run(() => integrations.createPreview(session, {
      connection: connection.id, operation, arguments: parsed, expected_connection_revision: connection.revision,
    }))
    if (result) setPreview(result)
  }

  async function approve() {
    if (!preview) return
    const result = await action.run(() => integrations.approve(session, preview.id, preview.digest))
    if (result) setApproval(result as Json)
  }

  return <section className="card" aria-labelledby="int-preview">
    <h2 id="int-preview">Previews and approvals</h2>
    {!connection ? <p>Select a connection to preview an operation.</p> : <form className="g-form" onSubmit={create}>
      <label>Operation<select value={operation} required onChange={event => setOperation(event.target.value)}>
        <option value="">Choose…</option>
        {operations.map(item => <option key={item.name} value={item.name}>{item.name} ({item.effect})</option>)}</select></label>
      <label className="g-wide">Arguments (JSON)<textarea value={args} rows={4} onChange={event => setArgs(event.target.value)} spellCheck={false} /></label>
      <button disabled={action.busy || !operation}>Create preview</button>
    </form>}
    {parseError ? <p role="alert" className="error">{parseError}</p> : null}
    <OperatorError error={action.error} />
    {preview ? <div className="g-detail" aria-live="polite">
      <p><strong>{preview.operation}</strong> · effect <Badge tone={preview.effect === 'remote_mutation' ? 'warn' : 'ok'}>{preview.effect}</Badge> · state <Badge tone={preview.state === 'open' ? 'ok' : 'muted'}>{preview.state}</Badge></p>
      <p>Target <code>{preview.target}</code>{preview.target_revision ? <> at <code>{preview.target_revision}</code></> : null}</p>
      <p>Preview digest <code className="g-digest">{preview.digest}</code> · expires {new Date(preview.expires_at).toLocaleString()}</p>
      {preview.side_effects.length ? <p>Side effects: {preview.side_effects.join(', ')}</p> : null}
      <details><summary>Exact payload and disclosure</summary><pre className="g-pre">{JSON.stringify({ payload: preview.payload, disclosure: preview.disclosure }, null, 2)}</pre></details>
      {preview.state === 'open' ? <button type="button" disabled={action.busy} onClick={() => void approve()}>Approve this exact digest</button> : null}
    </div> : null}
    {approval ? <div role="status" className="g-detail"><p>Approval recorded.</p><AttemptSummary value={approval} /></div> : null}
  </section>
}

function AttemptSummary({ value }: { value: Json }) {
  const state = typeof value.state === 'string' ? value.state : null
  const id = typeof value.id === 'string' ? value.id : typeof value.attempt === 'string' ? value.attempt : null
  return <p>Attempt <code>{id ?? 'unknown'}</code>{state ? <> · <AttemptState state={state} /></> : null}</p>
}

function AttemptState({ state }: { state: string }) {
  if (state === 'delivery_unknown') return <Badge tone="danger">delivery unknown — reconcile, do not retry</Badge>
  return <Badge tone={state === 'succeeded' ? 'ok' : ['admitted', 'dispatching'].includes(state) ? 'warn' : 'muted'}>{state}</Badge>
}

function Attempts({ session, onExpired }: { session: OperatorSession; onExpired: () => void }) {
  const list = useOperatorLoad(useCallback(() => integrations.attempts(session), [session]), onExpired)
  const action = useAction(onExpired)
  const [message, setMessage] = useState('')

  async function reconcile(item: Attempt) {
    const result = await action.run(() => integrations.reconcile(session, item.id, item.revision))
    if (result) { setMessage(`Attempt ${result.id}: ${result.state}, reconciliation ${result.reconciliation}.`); list.reload() }
  }

  const items = list.data?.items ?? []
  return <section className="card" aria-labelledby="int-attempts">
    <div className="section-heading"><h2 id="int-attempts">Attempts and reconciliation</h2>
      <button type="button" onClick={list.reload} disabled={list.loading}>Refresh</button></div>
    <p className="note">An attempt whose delivery is unknown is never retried automatically. Reconcile it against the provider by its attempt ID.</p>
    {list.loading ? <p role="status">Loading attempts…</p> : null}
    <OperatorError error={list.error} />
    {!list.loading && !list.error && items.length === 0 ? <p>No attempts recorded.</p> : null}
    {items.length ? <div className="inventory-scroll"><table className="g-table">
      <thead><tr><th scope="col">Attempt</th><th scope="col">Operation</th><th scope="col">State</th><th scope="col">Reconciliation</th><th scope="col">Updated</th><th scope="col">Action</th></tr></thead>
      <tbody>{items.map(item => <tr key={item.id} className={item.state === 'delivery_unknown' ? 'g-row-alert' : undefined}>
        <td><code>{item.id}</code></td><td>{item.operation}</td><td><AttemptState state={item.state} /></td>
        <td>{item.reconciliation}</td><td>{new Date(item.updated_at).toLocaleString()}</td>
        <td>{item.state === 'delivery_unknown' || item.reconciliation === 'pending' || item.reconciliation === 'ambiguous'
          ? <button type="button" disabled={action.busy} onClick={() => void reconcile(item)}>Reconcile</button> : '—'}</td></tr>)}</tbody>
    </table></div> : null}
    {message ? <p role="status">{message}</p> : null}
    <OperatorError error={action.error} />
  </section>
}

function CIProfiles({ session, onExpired }: { session: OperatorSession; onExpired: () => void }) {
  const list = useOperatorLoad(useCallback(() => integrations.ciProfiles(session), [session]), onExpired)
  const action = useAction(onExpired)
  const [cli, setCli] = useState('')
  const items = list.data?.items ?? []
  return <section className="card" aria-labelledby="int-ci">
    <h2 id="int-ci">CI execution profiles</h2>
    <p className="note">A profile pins the workflow file digest, protected ref, resolved commit, pinned actions, runner class and read-only token permissions. Profiles with production secrets, cloud identity, privileged follow-ups or deploy paths are refused; approval is terminal-only.</p>
    {list.loading ? <p role="status">Loading CI profiles…</p> : null}
    <OperatorError error={list.error} />
    {!list.loading && !list.error && items.length === 0 ? <p>No CI execution profiles proposed.</p> : null}
    {items.length ? <ul className="g-list">{items.map(item => <li key={item.id}>
      <p><strong>{item.repository}</strong> · <code>{item.workflow_path}</code> <Badge tone={item.review_status === 'approved' ? 'ok' : item.review_status === 'proposed' ? 'warn' : 'muted'}>{item.review_status}</Badge></p>
      <p className="note">ref {item.protected_ref} @ <code>{item.resolved_commit.slice(0, 12)}</code> · runner {item.runner_class} · workflow digest <code>{shortDigest(item.workflow_digest)}</code></p>
      <div className="g-badges">
        {(['production_secrets', 'cloud_identity', 'privileged_followup', 'deploy_path'] as const).map(flag =>
          <Badge key={flag} tone={item[flag] ? 'danger' : 'ok'}>{flag.replace('_', ' ')} {item[flag] ? 'present' : 'none'}</Badge>)}
        <Badge tone={item.downstream_reviewed ? 'ok' : 'warn'}>downstream {item.downstream_reviewed ? 'reviewed' : 'unreviewed'}</Badge>
      </div>
      {item.review_status === 'proposed' ? <button type="button" disabled={action.busy}
        onClick={() => { setCli(`buildlens integrations ci-approve ${session.project} ${item.id} ${item.digest} ${item.revision} --request-id {request}`); void action.run(() => integrations.approveCiProfile(session, item.id, item.digest, item.revision)) }}>Request approval</button> : null}
    </li>)}</ul> : null}
    <OperatorError error={action.error} cli={cli} />
  </section>
}
