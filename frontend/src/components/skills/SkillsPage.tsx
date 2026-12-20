import { useCallback, useState, type FormEvent } from 'react'
import type { OperatorSession } from '../../api/build'
import type { Json } from '../../api/operator'
import { skills, type ImportSession, type SkillDetail, type SkillRun, type SkillVersion } from '../../api/skills'
import { AuditLog, Badge, OperatorError, OperatorWorkspace } from '../operator/OperatorWorkspace'
import { shortDigest, useAction, useOperatorLoad } from '../operator/hooks'

/** Stage 36 skills workspace (/skills). */
export default function SkillsPage() {
  return <OperatorWorkspace eyebrow="Milestone G · Stage 36" title="Skills"
    intro={<>Typed, versioned engineering procedures. Imported packages stay quarantined until a terminal trust decision over the exact closure digest; scripts inside packages are inert and never run.</>}>
    {(session, expire) => <Workspace session={session} onExpired={expire} />}
  </OperatorWorkspace>
}

function Workspace({ session, onExpired }: { session: OperatorSession; onExpired: () => void }) {
  const inventory = useOperatorLoad(useCallback((signal: AbortSignal) => skills.inventory(session, null, signal), [session]), onExpired)
  const [selected, setSelected] = useState<string | null>(null)
  const auditLoad = useCallback((cursor: string | null) => skills.audit(session, cursor), [session])
  if (inventory.error) return <OperatorError error={inventory.error} />
  const items = inventory.data?.items ?? []
  return <>
    <section className="card" aria-labelledby="sk-inventory">
      <div className="section-heading"><h2 id="sk-inventory">Packages and versions</h2>
        <button type="button" onClick={inventory.reload} disabled={inventory.loading}>Refresh</button></div>
      {inventory.loading ? <p role="status">Loading skill inventory…</p> : null}
      {!inventory.loading && items.length === 0 ? <p>No skill versions are installed for this project.</p> : null}
      {items.length ? <div className="inventory-scroll"><table className="g-table">
        <thead><tr><th scope="col">Skill</th><th scope="col">Source</th><th scope="col">Trust</th><th scope="col">Notes</th><th scope="col">Closure</th><th scope="col" /></tr></thead>
        <tbody>{items.map(item => <tr key={item.id} aria-selected={selected === item.id}>
          <td><strong>{item.qualified_name}</strong> <span className="note">{item.version}</span><br /><span className="note">{item.title}</span></td>
          <td><SourceBadge source={item.source} /></td>
          <td><TrustBadge status={item.trust_status} /></td>
          <td><VersionNotes item={item} /></td>
          <td><code title={item.closure_digest}>{shortDigest(item.closure_digest)}</code></td>
          <td><button type="button" onClick={() => setSelected(item.id)}>Inspect</button></td></tr>)}</tbody>
      </table></div> : null}
    </section>
    {selected ? <VersionPanel key={selected} session={session} id={selected} onExpired={onExpired} onChanged={inventory.reload} /> : null}
    <Imports session={session} onExpired={onExpired} onImported={inventory.reload} />
    <Runs session={session} onExpired={onExpired} versions={items} />
    <AuditLog onExpired={onExpired} load={auditLoad} />
  </>
}

function SourceBadge({ source }: { source: SkillVersion['source'] }) {
  const label = { builtin: 'built-in', project: 'project', third_party: 'third-party' }[source]
  return <Badge tone={source === 'third_party' ? 'warn' : source === 'builtin' ? 'ok' : 'muted'}>{label}</Badge>
}

function TrustBadge({ status }: { status: SkillVersion['trust_status'] }) {
  return <Badge tone={status === 'approved' ? 'ok' : status === 'quarantined' ? 'warn' : 'danger'}>{status}</Badge>
}

function VersionNotes({ item }: { item: SkillVersion }) {
  return <div className="g-badges">
    {item.guidance_only ? <Badge tone="muted">guidance only</Badge> : null}
    {item.scripts.length ? <Badge tone="warn">{item.scripts.length} inert script{item.scripts.length > 1 ? 's' : ''}</Badge> : null}
    {item.provenance.gaps.length ? <Badge tone="warn">provenance gaps</Badge> : null}
    {item.unsupported_steps.length ? <Badge tone="danger">{item.unsupported_steps.length} unsupported step(s)</Badge> : null}
    {item.untrusted_text ? <Badge tone="muted">untrusted text</Badge> : null}
  </div>
}

function VersionPanel({ session, id, onExpired, onChanged }: { session: OperatorSession; id: string; onExpired: () => void; onChanged: () => void }) {
  const detail = useOperatorLoad<SkillDetail>(useCallback(() => skills.version(session, id), [session, id]), onExpired)
  const action = useAction(onExpired)
  const [file, setFile] = useState<SkillDetail['file'] | null>(null)
  const [cli, setCli] = useState('')
  const v = detail.data
  if (detail.loading) return <p role="status">Loading version…</p>
  if (detail.error || !v) return <OperatorError error={detail.error} />

  async function decide(decision: 'approved' | 'guidance_only' | 'rejected' | 'revoke') {
    if (!v) return
    const args = `--digest ${v.closure_digest} --revision ${v.revision} --request {request} --confirmation {digest}`
    setCli(decision === 'revoke' ? `buildlens skills revoke ${session.project} ${v.id} ${args}` : `buildlens skills trust ${session.project} ${v.id} --decision ${decision} ${args}`)
    const done = await action.run(() => decision === 'revoke'
      ? skills.revoke(session, v.id, v.closure_digest, v.revision)
      : skills.trust(session, v.id, decision, v.closure_digest, v.revision))
    if (done) onChanged()
  }

  async function open(path: string) {
    const result = await action.run(() => skills.version(session, id, path))
    if (result?.file) setFile(result.file)
  }

  return <section className="card" aria-labelledby="sk-version">
    <h2 id="sk-version">{v.qualified_name} <span className="note">{v.version}</span></h2>
    <div className="g-badges"><SourceBadge source={v.source} /><TrustBadge status={v.trust_status} />{v.executable ? <Badge tone="ok">executable</Badge> : <Badge tone="muted">not executable</Badge>}</div>
    <p>{v.description || <span className="note">No description.</span>}</p>
    {v.untrusted_text ? <p className="note">Name, title, description and file contents are untrusted, quoted data until this version is approved.</p> : null}
    <dl className="snapshot-details">
      <dt>Closure digest</dt><dd><code className="g-digest">{v.closure_digest}</code></dd>
      <dt>Content digest</dt><dd><code>{shortDigest(v.content_digest)}</code></dd>
      <dt>Provenance</dt><dd>{v.provenance.origin} · origin {v.provenance.verified_origin ? 'verified' : 'unverified'} · signer {v.provenance.signer_verification}{v.provenance.publisher_claim ? ` · publisher claim “${v.provenance.publisher_claim}” (unverified claim)` : ''}</dd>
      {v.provenance.gaps.length ? <><dt>Provenance gaps</dt><dd>{v.provenance.gaps.join(', ')}</dd></> : null}
      <dt>Operations</dt><dd>{v.requested_operations.join(', ') || '—'}</dd>
      {v.unsupported_steps.length ? <><dt>Unsupported</dt><dd>{v.unsupported_steps.join(', ')}</dd></> : null}
      <dt>License</dt><dd>{v.license ?? 'not declared'}</dd>
      <dt>Dependents</dt><dd>{v.dependents.length || 'none'}</dd>
    </dl>
    {v.scripts.length ? <p role="note" className="g-callout g-muted"><strong>Inert scripts.</strong> {v.scripts.join(', ')} are stored for review only. BuildLens never executes package scripts, hooks or binaries.</p> : null}
    <h3>Files</h3>
    <ul className="g-list">{v.files.map(item => <li key={item.path}><button type="button" className="link-button" onClick={() => void open(item.path)}>{item.path}</button> <span className="note">{item.role}</span></li>)}</ul>
    {file ? <div className="g-detail"><p><code>{file.path}</code> · {file.role} · {file.bytes} bytes {file.inert ? <Badge tone="warn">inert</Badge> : null} {file.untrusted ? <Badge tone="muted">untrusted</Badge> : null}</p>
      {file.text !== null ? <pre className="g-pre">{file.text}</pre> : <p className="note">Binary content is not displayed.</p>}</div> : null}
    <h3>Trust decision preview</h3>
    <p>A decision applies to closure digest <code className="g-digest">{v.closure_digest}</code> at revision {v.revision}. Approval is terminal-only.</p>
    <div className="g-actions">
      {v.trust_status !== 'approved' ? <>
        <button type="button" disabled={action.busy} onClick={() => void decide('approved')}>Request approval</button>
        <button type="button" disabled={action.busy} onClick={() => void decide('guidance_only')}>Request guidance-only</button>
        <button type="button" disabled={action.busy} onClick={() => void decide('rejected')}>Request rejection</button>
      </> : <button type="button" disabled={action.busy} onClick={() => void decide('revoke')}>Request revocation</button>}
    </div>
    <OperatorError error={action.error} cli={cli} />
    {v.trust_events.length ? <details><summary>Trust history ({v.trust_events.length})</summary><pre className="g-pre">{JSON.stringify(v.trust_events, null, 2)}</pre></details> : null}
  </section>
}

function toBase64(bytes: Uint8Array): string {
  let text = ''
  for (let i = 0; i < bytes.length; i += 0x8000) text += String.fromCharCode(...bytes.subarray(i, i + 0x8000))
  return btoa(text)
}

async function sha256(bytes: ArrayBuffer): Promise<string> {
  const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))
  return Array.from(hash, value => value.toString(16).padStart(2, '0')).join('')
}

function Imports({ session, onExpired, onImported }: { session: OperatorSession; onExpired: () => void; onImported: () => void }) {
  const action = useAction(onExpired)
  const [upload, setUpload] = useState<ImportSession | null>(null)
  const [result, setResult] = useState<Json | null>(null)
  const [root, setRoot] = useState('')
  const [attempts, setAttempts] = useState('')
  const [snapshot, setSnapshot] = useState('')
  const [directory, setDirectory] = useState('')

  async function uploadZip(file: File) {
    setResult(null)
    const data = await file.arrayBuffer()
    const digest = await sha256(data)
    await action.run(async () => {
      let current = await skills.openUpload(session, data.byteLength, digest)
      setUpload(current)
      const size = current.chunk_bytes ?? 256 * 1024
      const bytes = new Uint8Array(data)
      while (current.next_offset < bytes.length && current.state === 'open') {
        const chunk = bytes.subarray(current.next_offset, current.next_offset + size)
        current = await skills.uploadChunk(session, current.id, current.next_offset, toBase64(chunk), current.revision)
        setUpload(current)
      }
      const committed = await skills.commitUpload(session, current.id, current.revision)
      setResult(committed)
      onImported()
    })
  }

  async function github(event: FormEvent) {
    event.preventDefault()
    const done = await action.run(() => skills.importGithub(session, root.trim(), attempts.split(/[\s,]+/).filter(Boolean)))
    if (done) { setResult(done); onImported() }
  }

  async function project(event: FormEvent) {
    event.preventDefault()
    const done = await action.run(() => skills.importProject(session, snapshot.trim(), directory.trim() || undefined))
    if (done) { setResult(done); onImported() }
  }

  return <section className="card" aria-labelledby="sk-imports">
    <h2 id="sk-imports">Imports</h2>
    <p className="note">Every import lands in quarantine. Nothing is executable until a terminal trust decision.</p>
    <div className="g-grid">
      <div><h3>Upload a ZIP</h3>
        <label>Package archive<input type="file" accept=".zip,application/zip" disabled={action.busy}
          onChange={event => { const file = event.target.files?.[0]; if (file) void uploadZip(file); event.target.value = '' }} /></label>
        {upload ? <p role="status" aria-live="polite">Session <code>{upload.id}</code> · {upload.state} · {upload.received_bytes}/{upload.expected_total_bytes} bytes in {upload.chunks} chunk(s){upload.rejection_reason ? ` · rejected: ${upload.rejection_reason}` : ''}</p> : null}
      </div>
      <form onSubmit={github}><h3>GitHub import</h3>
        <label>Package root<input value={root} onChange={event => setRoot(event.target.value)} required maxLength={512} /></label>
        <label>Completed read attempt IDs<input value={attempts} onChange={event => setAttempts(event.target.value)} required placeholder="Stage 35 github.file_contents attempts" /></label>
        <button disabled={action.busy}>Import from attempts</button>
      </form>
      <form onSubmit={project}><h3>Project import</h3>
        <label>Snapshot<input value={snapshot} onChange={event => setSnapshot(event.target.value)} required maxLength={36} /></label>
        <label>Directory<input value={directory} onChange={event => setDirectory(event.target.value)} placeholder=".agents/skills/" maxLength={512} /></label>
        <button disabled={action.busy}>Discover project skills</button>
      </form>
    </div>
    <OperatorError error={action.error} />
    {result ? <details open><summary>Import result</summary><pre className="g-pre">{JSON.stringify(result, null, 2)}</pre></details> : null}
  </section>
}

function Runs({ session, onExpired, versions }: { session: OperatorSession; onExpired: () => void; versions: SkillVersion[] }) {
  const list = useOperatorLoad(useCallback(() => skills.runs(session), [session]), onExpired)
  const action = useAction(onExpired)
  const [version, setVersion] = useState('')
  const [snapshot, setSnapshot] = useState('')
  const [inputs, setInputs] = useState('{}')
  const [run, setRun] = useState<SkillRun | null>(null)
  const [handoffs, setHandoffs] = useState<Json | null>(null)
  const [parseError, setParseError] = useState('')
  const runnable = versions.filter(item => item.executable)

  async function create(event: FormEvent) {
    event.preventDefault()
    const chosen = runnable.find(item => item.id === version)
    if (!chosen) return
    let parsed: Json
    try { parsed = JSON.parse(inputs) as Json } catch { setParseError('Inputs must be a JSON object.'); return }
    setParseError('')
    const done = await action.run(() => skills.createRun(session, { version: chosen.id, closure_digest: chosen.closure_digest, snapshot: snapshot.trim(), inputs: parsed }))
    if (done) { setRun(done); list.reload() }
  }

  async function open(id: string) {
    setHandoffs(null)
    const done = await action.run(() => skills.run(session, id))
    if (done) setRun(done)
  }

  async function step(kind: 'advance' | 'cancel') {
    if (!run) return
    const done = await action.run(() => kind === 'advance' ? skills.advance(session, run.id, run.revision) : skills.cancel(session, run.id, run.revision))
    if (done) { setRun(done); list.reload() }
  }

  const items = list.data?.items ?? []
  return <section className="card" aria-labelledby="sk-runs">
    <div className="section-heading"><h2 id="sk-runs">Skill runs</h2><button type="button" onClick={list.reload} disabled={list.loading}>Refresh</button></div>
    <form className="g-form" onSubmit={create}>
      <label>Approved version<select value={version} onChange={event => setVersion(event.target.value)} required>
        <option value="">Choose…</option>{runnable.map(item => <option key={item.id} value={item.id}>{item.qualified_name} {item.version}</option>)}</select></label>
      <label>Snapshot<input value={snapshot} onChange={event => setSnapshot(event.target.value)} required maxLength={36} /></label>
      <label className="g-wide">Inputs (JSON)<textarea rows={3} value={inputs} onChange={event => setInputs(event.target.value)} spellCheck={false} /></label>
      <button disabled={action.busy || !runnable.length}>Start run</button>
    </form>
    {!runnable.length ? <p className="note">No executable (approved, non-guidance) version is available.</p> : null}
    {parseError ? <p role="alert" className="error">{parseError}</p> : null}
    <OperatorError error={action.error} />
    {list.loading ? <p role="status">Loading runs…</p> : null}
    <OperatorError error={list.error} />
    {!list.loading && !list.error && items.length === 0 ? <p>No skill runs yet.</p> : null}
    {items.length ? <ul className="g-list">{items.map(item => <li key={item.id}>
      <button type="button" className="link-button" onClick={() => void open(item.id)}>{item.qualified_name}</button> <RunBadge state={item.state} /> <span className="note">{new Date(item.created_at).toLocaleString()} · verification {item.verification_outcome}</span></li>)}</ul> : null}
    {run ? <div className="g-detail" aria-live="polite">
      <p><strong>{run.qualified_name}</strong> <RunBadge state={run.state} /> · verification <code>{run.verification_outcome}</code>{run.code ? <> · code <code>{run.code}</code></> : null}{typeof run.time_remaining_seconds === 'number' ? ` · ${run.time_remaining_seconds}s remaining` : ''}</p>
      {run.unavailable_operations?.length ? <p className="note">Unavailable operations: {run.unavailable_operations.join(', ')}</p> : null}
      {run.pending_decisions?.length ? <p role="status">Waiting on approval: {run.pending_decisions.map(item => item.name).join(', ')}. Approve the linked record in its own workspace, then advance.</p> : null}
      {run.steps?.length ? <div className="inventory-scroll"><table className="g-table">
        <thead><tr><th scope="col">#</th><th scope="col">Step</th><th scope="col">Operation</th><th scope="col">Status</th><th scope="col">Linked record</th></tr></thead>
        <tbody>{run.steps.map(item => <tr key={item.ordinal}><td>{item.ordinal}</td><td>{item.spec.name}{item.spec.mandatory ? '' : ' (optional)'}</td><td><code>{item.spec.operation}</code></td>
          <td>{item.status}{item.code ? <> · <code>{item.code}</code></> : null}{item.gaps.length ? <span className="note"> · {item.gaps.join(', ')}</span> : null}</td>
          <td>{item.link ? <code>{JSON.stringify(item.link)}</code> : '—'}</td></tr>)}</tbody>
      </table></div> : null}
      <div className="g-actions">
        {!['completed', 'failed', 'blocked', 'partial', 'cancelled'].includes(run.state) ? <>
          <button type="button" disabled={action.busy} onClick={() => void step('advance')}>Advance</button>
          <button type="button" disabled={action.busy} onClick={() => void step('cancel')}>Cancel run</button></> : null}
        <button type="button" disabled={action.busy} onClick={() => void action.run(() => skills.handoffs(session, run.id)).then(value => value && setHandoffs(value))}>Show handoffs</button>
      </div>
      {handoffs ? <details open><summary>Handoff suggestions (never auto-created)</summary><pre className="g-pre">{JSON.stringify(handoffs, null, 2)}</pre></details> : null}
    </div> : null}
  </section>
}

function RunBadge({ state }: { state: SkillRun['state'] }) {
  return <Badge tone={state === 'completed' ? 'ok' : ['failed', 'blocked'].includes(state) ? 'danger' : state === 'cancelled' ? 'muted' : 'warn'}>{state}</Badge>
}
