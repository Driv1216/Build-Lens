import { useCallback, useState, type FormEvent } from 'react'
import type { OperatorSession } from '../../api/build'
import type { Json } from '../../api/operator'
import {
  PATH_STATUSES, reviews, type Coverage, type DeclarationMatch, type Finding, type MatcherMode,
  type Origin, type PathStatus, type Policy, type Publication, type Recommendation, type ReviewRun,
} from '../../api/reviews'
import { AuditLog, Badge, OperatorError, OperatorWorkspace } from '../operator/OperatorWorkspace'
import { shortDigest, useAction, useOperatorLoad } from '../operator/hooks'

/** Stage 37 semantic review workspace (/reviews). */
export default function ReviewsPage() {
  return <OperatorWorkspace eyebrow="Milestone G · Stage 37" title="Reviews"
    intro={<>Semantic review of one frozen comparison under a project policy. Coverage is reported per dimension; a partial or truncated review never shows an unqualified clean result. Policy activation and exceptions are terminal-only.</>}>
    {(session, expire) => <Workspace session={session} onExpired={expire} />}
  </OperatorWorkspace>
}

function Workspace({ session, onExpired }: { session: OperatorSession; onExpired: () => void }) {
  const list = useOperatorLoad(useCallback((signal: AbortSignal) => reviews.list(session, null, signal), [session]), onExpired)
  const [selected, setSelected] = useState<string | null>(null)
  const auditLoad = useCallback((cursor: string | null) => reviews.audit(session, cursor), [session])
  if (list.error) return <OperatorError error={list.error} />
  const items = list.data?.items ?? []
  return <>
    <CreateReview session={session} onExpired={onExpired} onCreated={run => { list.reload(); setSelected(run.id) }} />
    <section className="card" aria-labelledby="rv-list">
      <div className="section-heading"><h2 id="rv-list">Reviews</h2><button type="button" onClick={list.reload} disabled={list.loading}>Refresh</button></div>
      {list.loading ? <p role="status">Loading reviews…</p> : null}
      {!list.loading && items.length === 0 ? <p>No reviews for this project yet.</p> : null}
      {items.length ? <ul className="g-list">{items.map(item => <li key={item.id}>
        <button type="button" className="link-button" onClick={() => setSelected(item.id)} aria-current={selected === item.id}>{item.origin} review · {new Date(item.created_at).toLocaleString()}</button>{' '}
        <Badge tone={item.state === 'completed' ? 'ok' : 'warn'}>{item.state}</Badge> <span className="note">matcher {item.matcher_mode}{item.series ? ` · series ${item.series}` : ''}</span></li>)}</ul> : null}
    </section>
    {selected ? <ReviewDetail key={selected} session={session} id={selected} onExpired={onExpired} /> : null}
    <Policies session={session} onExpired={onExpired} />
    <Exceptions session={session} onExpired={onExpired} />
    <AuditLog onExpired={onExpired} load={auditLoad} />
  </>
}

function CreateReview({ session, onExpired, onCreated }: { session: OperatorSession; onExpired: () => void; onCreated: (run: ReviewRun) => void }) {
  const action = useAction(onExpired)
  const [kind, setKind] = useState<Origin['kind']>('snapshots')
  const [fields, setFields] = useState<Record<string, string>>({})
  const [series, setSeries] = useState('')
  const [mode, setMode] = useState<MatcherMode | ''>('')
  const set = (name: string) => (event: { target: { value: string } }) => setFields(current => ({ ...current, [name]: event.target.value }))
  const value = (name: string) => (fields[name] ?? '').trim()

  function origin(): Origin {
    if (kind === 'snapshots') return { kind, base: value('base'), head: value('head') }
    if (kind === 'build') return { kind, run: value('run'), checkpoint: value('checkpoint') }
    if (kind === 'patch') return { kind, base: value('base'), patch: fields.patch ?? '' }
    return { kind, connection: value('connection'), pull_number: Number(value('pull_number')), pull_request: value('pull_request'),
      files: value('files').split(/[\s,]+/).filter(Boolean), base_snapshot: value('base_snapshot') || null, head_snapshot: value('head_snapshot') || null }
  }

  async function submit(event: FormEvent) {
    event.preventDefault()
    const run = await action.run(() => reviews.create(session, { origin: origin(), series: series.trim() || null, matcher_mode: mode || null }))
    if (run) onCreated(run)
  }

  const input = (name: string, label: string, extra: Json = {}) =>
    <label key={name}>{label}<input value={fields[name] ?? ''} onChange={set(name)} required={extra.required !== false} maxLength={typeof extra.max === 'number' ? extra.max : 200} /></label>
  return <section className="card" aria-labelledby="rv-create">
    <h2 id="rv-create">Create a review</h2>
    <form className="g-form" onSubmit={submit}>
      <label>Origin<select value={kind} onChange={event => setKind(event.target.value as Origin['kind'])}>
        <option value="snapshots">Two snapshots</option><option value="build">Build checkpoint</option>
        <option value="patch">Patch over a snapshot</option><option value="github_pr">GitHub pull request (Stage 35 reads)</option></select></label>
      {kind === 'snapshots' ? [input('base', 'Base snapshot', { max: 36 }), input('head', 'Head snapshot', { max: 36 })] : null}
      {kind === 'build' ? [input('run', 'Build run', { max: 36 }), input('checkpoint', 'Checkpoint digest', { max: 64 })] : null}
      {kind === 'patch' ? <>{input('base', 'Base snapshot', { max: 36 })}<label className="g-wide">Unified patch<textarea rows={5} value={fields.patch ?? ''} onChange={set('patch')} required spellCheck={false} /></label></> : null}
      {kind === 'github_pr' ? [input('connection', 'Connection', { max: 36 }), input('pull_number', 'Pull number', { max: 10 }),
        input('pull_request', 'github.pull_request attempt', { max: 36 }), input('files', 'github.pull_request_files attempts', { max: 2000 }),
        input('base_snapshot', 'Base snapshot (optional)', { required: false, max: 36 }), input('head_snapshot', 'Head snapshot (optional)', { required: false, max: 36 })] : null}
      <label>Series<input value={series} onChange={event => setSeries(event.target.value)} maxLength={200} placeholder="optional, e.g. pr:42" /></label>
      <label>Matcher<select value={mode} onChange={event => setMode(event.target.value as MatcherMode | '')}>
        <option value="">Server default</option><option value="exact">exact (production baseline)</option><option value="calibrated">calibrated (edited moves)</option></select></label>
      <button disabled={action.busy}>{action.busy ? 'Reviewing…' : 'Freeze and review'}</button>
    </form>
    <OperatorError error={action.error} />
  </section>
}

export function CoverageBadges({ coverage }: { coverage: Coverage }) {
  const semanticTone = coverage.analyzed === coverage.eligible ? 'ok' : 'warn'
  return <div className="g-badges" aria-label="Coverage">
    <Badge tone={coverage.manifest === 'complete' && !coverage.unknown_paths ? 'ok' : 'warn'}>manifest {coverage.manifest}{coverage.unknown_paths ? ' · unknown paths' : ''}</Badge>
    <Badge tone={semanticTone}>semantic {coverage.analyzed}/{coverage.eligible} ({Math.round(coverage.semantic_ratio * 100)}%)</Badge>
    <Badge tone={coverage.impact === 'complete' ? 'ok' : 'warn'}>impact {coverage.impact}{coverage.impact_frontier ? ` · frontier ${coverage.impact_frontier}` : ''}</Badge>
    <Badge tone={coverage.execution === 'observed' ? 'ok' : 'muted'}>execution {coverage.execution}</Badge>
    {coverage.caps_reached.length ? <Badge tone="danger">caps {coverage.caps_reached.join(', ')}</Badge> : null}
  </div>
}

function complete(coverage: Coverage): boolean {
  return coverage.manifest === 'complete' && !coverage.unknown_paths && coverage.analyzed === coverage.eligible
    && coverage.impact === 'complete' && coverage.caps_reached.length === 0
}

export function Outcome({ recommendation, coverage }: { recommendation: Recommendation; coverage: Coverage }) {
  const partial = !complete(coverage)
  if (recommendation.outcome === 'no_blocking_findings' && partial) {
    return <p role="status" className="g-callout g-muted"><strong>No blocking findings in the analyzed scope only.</strong> Coverage is partial, so clearance is withheld. This is not a clean result.</p>
  }
  const tone = recommendation.outcome === 'request_changes' ? 'danger' : recommendation.outcome === 'incomplete' ? 'warn' : recommendation.outcome === 'comment' ? 'warn' : 'ok'
  return <p role="status">Outcome <Badge tone={tone}>{recommendation.outcome.replaceAll('_', ' ')}</Badge> · clearance <Badge tone={recommendation.clearance === 'cleared' && !partial ? 'ok' : 'muted'}>{partial ? 'withheld' : recommendation.clearance}</Badge>
    {recommendation.withheld.length ? <span className="note"> · withheld: {recommendation.withheld.join(', ')}</span> : null}</p>
}

function ReviewDetail({ session, id, onExpired }: { session: OperatorSession; id: string; onExpired: () => void }) {
  const run = useOperatorLoad(useCallback(() => reviews.get(session, id), [session, id]), onExpired)
  if (run.loading) return <p role="status">Loading review…</p>
  if (run.error || !run.data) return <OperatorError error={run.error} />
  const r = run.data
  return <>
    <section className="card" aria-labelledby="rv-detail">
      <h2 id="rv-detail">Review <code>{shortDigest(r.id)}</code> · {r.origin}</h2>
      <CoverageBadges coverage={r.coverage} />
      <Outcome recommendation={r.recommendation} coverage={r.coverage} />
      <p className="note">Matcher <code>{r.matcher_mode}</code> · comparison <code title={r.comparison.digest}>{shortDigest(r.comparison.digest)}</code>{r.comparison.metadata_only ? ' · metadata only' : ''}{!r.comparison.introduction_claims ? ' · baseline unavailable (introduction not claimed)' : ''} · model pass {r.model_pass}</p>
      {r.gaps.length || r.comparison.gaps.length ? <p className="note">Gaps: {[...r.comparison.gaps, ...r.gaps].join(', ')}</p> : null}
      {r.coverage.continuation ? <p className="note">More paths remain. Continue with the next slice of the same frozen comparison from the CLI (<code>--cursor</code>).</p> : null}
      {Object.entries(r.evaluated).some(([, value]) => value !== 'evaluated') ? <details><summary>Rules not evaluated</summary><ul>{Object.entries(r.evaluated).filter(([, value]) => value !== 'evaluated').map(([rule, reason]) => <li key={rule}><code>{rule}</code>: {reason}</li>)}</ul></details> : null}
    </section>
    <Paths session={session} id={id} onExpired={onExpired} />
    <Matches session={session} id={id} onExpired={onExpired} />
    <Findings session={session} id={id} onExpired={onExpired} />
    <Publications session={session} review={r} onExpired={onExpired} onChanged={run.reload} />
  </>
}

function Paths({ session, id, onExpired }: { session: OperatorSession; id: string; onExpired: () => void }) {
  const [status, setStatus] = useState<PathStatus | ''>('')
  const rows = useOperatorLoad(useCallback(() => reviews.paths(session, id, status), [session, id, status]), onExpired)
  const items = rows.data?.items ?? []
  return <section className="card" aria-labelledby="rv-paths">
    <div className="section-heading"><h2 id="rv-paths">Changed paths</h2>
      <label>Status<select value={status} onChange={event => setStatus(event.target.value as PathStatus | '')}>
        <option value="">All</option>{PATH_STATUSES.map(item => <option key={item} value={item}>{item}</option>)}</select></label></div>
    {rows.loading ? <p role="status">Loading paths…</p> : null}
    <OperatorError error={rows.error} />
    {!rows.loading && !rows.error && items.length === 0 ? <p>No paths match this filter.</p> : null}
    {items.length ? <div className="inventory-scroll"><table className="g-table">
      <thead><tr><th scope="col">Path</th><th scope="col">Change</th><th scope="col">Status</th><th scope="col">Eligibility</th><th scope="col">Parse</th><th scope="col">Proof coverage</th></tr></thead>
      <tbody>{items.map(item => <tr key={item.ordinal}><td><code>{item.previous_path ? `${item.previous_path} → ` : ''}{item.path}</code></td><td>{item.change}</td><td>{item.status}</td>
        <td>{item.eligibility}{item.gap_reason ? <span className="note"> · {item.gap_reason}</span> : null}</td><td>{item.parse_status}</td>
        <td><Badge tone={item.proof_coverage === 'analyzed' ? 'ok' : item.proof_coverage === 'not_applicable' ? 'muted' : 'warn'}>{item.proof_coverage}</Badge></td></tr>)}</tbody>
    </table></div> : null}
    {rows.data?.after !== null && rows.data?.after !== undefined ? <p className="note">More rows exist beyond this page.</p> : null}
  </section>
}

const UNCERTAIN = new Set(['ambiguous', 'split', 'merged', 'copied'])

function Matches({ session, id, onExpired }: { session: OperatorSession; id: string; onExpired: () => void }) {
  const loader = useCallback(async () => {
    const [matches, base, head] = await Promise.all([reviews.matches(session, id), reviews.declarations(session, id, 'base'), reviews.declarations(session, id, 'head')])
    const names = new Map([...base.items, ...head.items].map(item => [item.key, item.qualified_name] as const))
    return { matches, names }
  }, [session, id])
  const data = useOperatorLoad(loader, onExpired)
  if (data.loading) return <p role="status">Loading declaration matches…</p>
  if (data.error || !data.data) return <OperatorError error={data.error} />
  const { matches, names } = data.data
  const name = (key: string | null) => key ? names.get(key) ?? shortDigest(key) : '—'
  const paired = matches.items.filter(item => item.base && item.head && !UNCERTAIN.has(item.kind))
  const uncertain = matches.items.filter(item => UNCERTAIN.has(item.kind) || (!(item.base && item.head) && item.candidates.length))
  const row = (item: DeclarationMatch) => <tr key={item.ordinal}><td>{item.kind}</td><td><code>{name(item.base)}</code></td><td><code>{name(item.head)}</code></td>
    <td><Badge tone={item.confidence === 'exact' ? 'ok' : item.confidence === 'heuristic' ? 'warn' : 'muted'}>{item.confidence}</Badge></td>
    <td>{item.score !== null ? item.score.toFixed(2) : '—'}{item.lead !== null ? ` (lead ${item.lead.toFixed(2)})` : ''}</td>
    <td>{item.candidates.length ? item.candidates.map(c => `${name(c.key)} ${c.score.toFixed(2)}`).join('; ') : '—'}</td></tr>
  const head = <thead><tr><th scope="col">Kind</th><th scope="col">Base</th><th scope="col">Head</th><th scope="col">Confidence</th><th scope="col">Score</th><th scope="col">Candidates</th></tr></thead>
  return <section className="card" aria-labelledby="rv-matches">
    <h2 id="rv-matches">Declarations and matches</h2>
    <p className="note">{matches.note} Heuristic (calibrated) matches never transfer history or exceptions.</p>
    <h3>Paired ({paired.length})</h3>
    {paired.length ? <div className="inventory-scroll"><table className="g-table">{head}<tbody>{paired.map(row)}</tbody></table></div> : <p>No paired declarations.</p>}
    <h3>Ambiguous or uncertain ({uncertain.length})</h3>
    {uncertain.length ? <div className="inventory-scroll"><table className="g-table">{head}<tbody>{uncertain.map(row)}</tbody></table></div> : <p>No ambiguous candidates.</p>}
    {matches.after !== null ? <p className="note">More matches exist beyond this page.</p> : null}
  </section>
}

function Findings({ session, id, onExpired }: { session: OperatorSession; id: string; onExpired: () => void }) {
  const [unsupported, setUnsupported] = useState(false)
  const data = useOperatorLoad(useCallback(() => reviews.findings(session, id, unsupported), [session, id, unsupported]), onExpired)
  const items: Finding[] = data.data?.items ?? []
  return <section className="card" aria-labelledby="rv-findings">
    <div className="section-heading"><h2 id="rv-findings">Findings</h2>
      <label className="g-inline"><input type="checkbox" checked={unsupported} onChange={event => setUnsupported(event.target.checked)} /> Include unsupported (omitted) claims</label></div>
    <p className="note">Proof classes are review-local adjudications (demonstrated, supported risk, unresolved or conflicting, unsupported). They are not Knowledge claims and never enter <code>claims.v1</code>.</p>
    {data.loading ? <p role="status">Loading findings…</p> : null}
    <OperatorError error={data.error} />
    {!data.loading && !data.error && items.length === 0 ? <p>No findings in the analyzed scope.</p> : null}
    {items.length ? <ul className="g-list">{items.map(item => {
      const anchor = item.after ?? item.before
      return <li key={item.id} className="g-finding">
        <p><Badge tone={item.severity === 'critical' || item.severity === 'high' ? 'danger' : 'warn'}>{item.severity}</Badge> <strong><code>{item.rule}</code></strong> · <Badge tone={item.evidence_class === 'demonstrated' ? 'danger' : item.evidence_class === 'supported_risk' ? 'warn' : 'muted'}>{item.evidence_class.replaceAll('_', ' ')}</Badge> · match <code>{item.match_confidence}</code> · history <code>{item.history}</code> · {item.introduced}
          {item.decision ? <> · <Badge tone={item.decision.disposition === 'blocking' ? 'danger' : 'muted'}>{item.decision.disposition}</Badge></> : null}</p>
        {anchor ? <p className="note"><code>{anchor.path}{anchor.line ? `:${anchor.line}` : ''}</code></p> : null}
        <p>{item.observed}</p>
        <p className="note">Expected: {item.expected}</p>
        {item.counterevidence.length ? <p className="note">Counterevidence ({item.counterevidence.length}): {item.counterevidence.map(c => c.kind).join(', ')}</p> : null}
        {item.uncertainty.length ? <p className="note">Uncertainty: {item.uncertainty.join(', ')}</p> : null}
        <details><summary>Correction and verification</summary><p>{item.correction}</p><p>{item.verification}</p><p className="note">Finding ID <code>{item.id}</code> · independent roots {item.independent_roots}</p></details>
      </li>
    })}</ul> : null}
  </section>
}

function PublicationState({ item }: { item: Publication }) {
  if (item.state === 'published_stale') return <Badge tone="warn">published to an older head (stale) — head moved to {item.observed_head?.slice(0, 12) ?? 'unknown'}</Badge>
  if (item.state === 'delivery_unknown') return <Badge tone="danger">delivery unknown — reconcile attempt {item.external_attempt ?? '—'}</Badge>
  return <Badge tone={item.state === 'published' ? 'ok' : item.state === 'previewed' ? 'warn' : 'muted'}>{item.state}</Badge>
}

function Publications({ session, review, onExpired, onChanged }: { session: OperatorSession; review: ReviewRun; onExpired: () => void; onChanged: () => void }) {
  const action = useAction(onExpired)
  const [event, setEvent] = useState<'COMMENT' | 'REQUEST_CHANGES'>('COMMENT')
  const [preview, setPreview] = useState<Publication | null>(null)
  if (review.origin !== 'github_pr') return null

  async function create() {
    const done = await action.run(() => reviews.previewPublication(session, review.id, event, null))
    if (done) { setPreview(done); onChanged() }
  }
  async function approve(item: Publication) {
    const done = await action.run(() => reviews.approvePublication(session, item.id, item.digest, item.revision))
    if (done) { setPreview(done); onChanged() }
  }
  async function reconcile(item: Publication) {
    const done = await action.run(() => reviews.reconcilePublication(session, item.id, item.revision))
    if (done) { setPreview(done); onChanged() }
  }

  const items = [...(preview ? [preview] : []), ...(review.publications ?? []).filter(item => item.id !== preview?.id)]
  return <section className="card" aria-labelledby="rv-pub">
    <h2 id="rv-pub">Commit-pinned publication</h2>
    <p className="note">A publication is pinned to the reviewed commit. If the pull request head moves before delivery it is recorded as <code>published_stale</code>; an unconfirmed send is <code>delivery_unknown</code> and must be reconciled, never resent. <code>APPROVE</code> is never offered.</p>
    <div className="g-actions">
      <label>Event<select value={event} onChange={item => setEvent(item.target.value as 'COMMENT' | 'REQUEST_CHANGES')}><option value="COMMENT">COMMENT</option><option value="REQUEST_CHANGES">REQUEST_CHANGES</option></select></label>
      <button type="button" disabled={action.busy} onClick={() => void create()}>Preview publication</button>
    </div>
    <OperatorError error={action.error} />
    {items.length ? <ul className="g-list">{items.map(item => <li key={item.id}>
      <p>{item.repository}#{item.pull_number} @ <code>{item.commit.slice(0, 12)}</code> · {item.event} · <PublicationState item={item} /></p>
      <p className="note">Digest <code className="g-digest">{item.digest}</code> · {item.findings.length} finding(s) · head clearance {item.current_head_clearance}{item.code ? ` · ${item.code}` : ''}</p>
      {item.body ? <details><summary>Exact body</summary><pre className="g-pre">{item.body}</pre></details> : null}
      <div className="g-actions">
        {item.state === 'previewed' ? <button type="button" disabled={action.busy} onClick={() => void approve(item)}>Approve this exact digest</button> : null}
        {item.state === 'delivery_unknown' ? <button type="button" disabled={action.busy} onClick={() => void reconcile(item)}>Reconcile</button> : null}
      </div></li>)}</ul> : <p>No publications for this review.</p>}
  </section>
}

function Policies({ session, onExpired }: { session: OperatorSession; onExpired: () => void }) {
  const loader = useCallback(async () => {
    const [list, active] = await Promise.all([reviews.policies(session), reviews.activePolicy(session)])
    return { list, active: active.active }
  }, [session])
  const data = useOperatorLoad(loader, onExpired)
  const action = useAction(onExpired)
  const [draft, setDraft] = useState('{\n  "enabled_rules": ["api.removed_declaration"],\n  "reason": "Describe why this policy applies."\n}')
  const [dryRun, setDryRun] = useState<Json | null>(null)
  const [parseError, setParseError] = useState('')
  const [cli, setCli] = useState('')

  async function propose(event: FormEvent) {
    event.preventDefault()
    let body: Json
    try { body = JSON.parse(draft) as Json } catch { setParseError('The policy body must be JSON.'); return }
    setParseError('')
    const done = await action.run(() => reviews.proposePolicy(session, body))
    if (done) data.reload()
  }
  async function preview(item: Policy) {
    const done = await action.run(() => reviews.previewPolicy(session, item.id))
    if (done) setDryRun(done)
  }

  const items = data.data?.list.items ?? []
  return <section className="card" aria-labelledby="rv-policies">
    <h2 id="rv-policies">Review policy</h2>
    {data.loading ? <p role="status">Loading policies…</p> : null}
    <OperatorError error={data.error} />
    {data.data ? <p>Active: {data.data.active ? <>revision {data.data.active.revision} <code>{shortDigest(data.data.active.digest)}</code></> : <span className="note">none (the BuildLens proposed default applies)</span>}</p> : null}
    {items.length ? <ul className="g-list">{items.map(item => <li key={item.id}>
      <p>Revision {item.revision} · <Badge tone={item.state === 'active' ? 'ok' : item.state === 'proposed' ? 'warn' : 'muted'}>{item.state}</Badge> · by {item.author} · digest <code>{shortDigest(item.digest)}</code></p>
      <div className="g-actions">
        <button type="button" disabled={action.busy} onClick={() => void preview(item)}>Dry-run preview</button>
        {item.state === 'proposed' ? <button type="button" disabled={action.busy} onClick={() => { setCli(`buildlens review policy activate ${session.project} ${item.id} --digest ${item.digest} --revision ${item.record_revision} --request {request} --confirmation {digest}`); void action.run(() => reviews.activatePolicy(session, item.id, item.digest, item.record_revision)) }}>Request activation</button> : null}
      </div></li>)}</ul> : null}
    {dryRun ? <details open><summary>Dry run (historical verdicts are not modified)</summary><pre className="g-pre">{JSON.stringify(dryRun, null, 2)}</pre></details> : null}
    <form onSubmit={propose}>
      <label>Propose a policy revision (<code>review-policy.v1</code> body)<textarea rows={6} value={draft} onChange={event => setDraft(event.target.value)} spellCheck={false} /></label>
      <button disabled={action.busy}>Propose</button>
    </form>
    {parseError ? <p role="alert" className="error">{parseError}</p> : null}
    <OperatorError error={action.error} cli={cli} />
  </section>
}

function Exceptions({ session, onExpired }: { session: OperatorSession; onExpired: () => void }) {
  const data = useOperatorLoad(useCallback(() => reviews.exceptions(session), [session]), onExpired)
  const action = useAction(onExpired)
  const [finding, setFinding] = useState('')
  const [reason, setReason] = useState('')
  const [expires, setExpires] = useState('')
  const [cli, setCli] = useState('')

  async function propose(event: FormEvent) {
    event.preventDefault()
    const done = await action.run(() => reviews.proposeException(session, finding.trim(), reason.trim(), new Date(expires).toISOString()))
    if (done) data.reload()
  }

  const items = data.data?.items ?? []
  return <section className="card" aria-labelledby="rv-exceptions">
    <h2 id="rv-exceptions">Exceptions</h2>
    <p className="note">An exception is scoped to one cause fingerprint and rule under the active policy, expires, and is approved only from a terminal.</p>
    {data.loading ? <p role="status">Loading exceptions…</p> : null}
    <OperatorError error={data.error} />
    {!data.loading && !data.error && items.length === 0 ? <p>No exceptions.</p> : null}
    {items.length ? <ul className="g-list">{items.map(item => <li key={item.id}>
      <p><code>{item.rule}</code> · <Badge tone={item.in_force ? 'warn' : 'muted'}>{item.state}{item.in_force ? ' · in force' : ''}</Badge> · expires {new Date(item.expires_at).toLocaleString()}</p>
      <p className="note">{item.reason} · owner {item.owner} · digest <code>{shortDigest(item.digest)}</code></p>
      {item.state === 'proposed' ? <button type="button" disabled={action.busy} onClick={() => { setCli(`buildlens review exception approve ${session.project} ${item.id} --digest ${item.digest} --revision ${item.record_revision} --request {request} --confirmation {digest}`); void action.run(() => reviews.activateException(session, item.id, item.digest, item.record_revision)) }}>Request approval</button> : null}
    </li>)}</ul> : null}
    <form className="g-form" onSubmit={propose}>
      <label>Finding ID<input value={finding} onChange={event => setFinding(event.target.value)} required maxLength={36} /></label>
      <label>Reason<input value={reason} onChange={event => setReason(event.target.value)} required maxLength={400} /></label>
      <label>Expires at<input type="datetime-local" value={expires} onChange={event => setExpires(event.target.value)} required /></label>
      <button disabled={action.busy}>Propose exception</button>
    </form>
    <OperatorError error={action.error} cli={cli} />
  </section>
}
