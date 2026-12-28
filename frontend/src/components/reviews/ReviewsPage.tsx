import { useState, type FormEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import type { OperatorSession } from '../../api/build'
import { ApiError } from '../../api/http'
import { listSnapshots } from '../../api/jobs'
import { keys } from '../../api/keys'
import type { Json } from '../../api/operator'
import {
  PATH_STATUSES, reviews, type Coverage, type DeclarationMatch, type Finding, type MatcherMode,
  type Origin, type PathStatus, type Policy, type Publication, type Recommendation, type ReviewRun,
} from '../../api/reviews'
import { useProject } from '../../project/context'
import { SessionGate } from '../../session/SessionGate'
import { Page } from '../../shell/Page'
import {
  ApprovalSheet, Button, DataTable, Digest, ErrorNotice, Loading, Panel, SelectField,
  StatusWord, TextArea, TextField,
} from '../../ui'
import { phrase, useCursorList, useWrite, when } from '../operator/paired'
import { AuditTable, CursorTable, Raw, WriteError } from '../operator/parts'
import '../operator/operator.css'
import '../operator/paired.css'

/** Stage 37 semantic review workspace (/reviews). Reviews are advisory, never a blocking gate. */
export default function ReviewsPage() {
  return <Page title="Review" className="g-shell"
    description="Check one change against the rules of this project. A review advises and never blocks work. When part of the change was not covered, the result says so and is never called clean. Rules and exceptions are approved in a terminal.">
    <SessionGate>{session => <Workspace session={session} />}</SessionGate>
  </Page>
}

function Workspace({ session }: { session: OperatorSession }) {
  const listKey = keys.paired(session.project, 'reviews', 'list')
  const list = useCursorList(listKey, (cursor, signal) => reviews.list(session, cursor, signal))
  const [selected, setSelected] = useState<string | null>(null)
  const [showAudit, setShowAudit] = useState(false)
  const auditList = useCursorList(keys.paired(session.project, 'reviews', 'audit'), (cursor, signal) => reviews.audit(session, cursor, signal), showAudit)

  return <div className="stack">
    <CreateReview session={session} onCreated={run => setSelected(run.id)} />
    <Panel title="Reviews" actions={<Button variant="quiet" busy={list.isFetching} onClick={() => void list.refetch()}>Refresh</Button>}>
      <CursorTable query={list} loading="Loading reviews…" caption="Frozen reviews, newest first" empty="No reviews for this project yet."
        rowKey={item => item.id} selectedKey={selected ?? undefined} columns={[
          { id: 'origin', header: 'Origin', cell: item => <Button variant="quiet" aria-pressed={selected === item.id} onClick={() => setSelected(item.id)}>{phrase(item.origin)}, {when(item.created_at)}</Button> },
          { id: 'state', header: 'State', cell: item => <StatusWord tone={item.state === 'completed' ? 'ok' : item.state === 'failed' ? 'fail' : 'warn'}>{phrase(item.state)}</StatusWord> },
          { id: 'matcher', header: 'Matcher', cell: item => <>{item.matcher_mode}{item.series ? <span className="muted">, {item.series}</span> : null}</> },
          { id: 'outcome', header: 'Outcome', cell: item => item.recommendation ? phrase(item.recommendation.outcome) : 'Not recorded' },
        ]} />
    </Panel>
    {selected ? <ReviewDetail key={selected} session={session} id={selected} /> : null}
    <Policies session={session} />
    <Exceptions session={session} />
    <Panel title="Audit log" actions={<Button busy={auditList.isFetching} onClick={() => showAudit ? void auditList.refetch() : setShowAudit(true)}>{showAudit ? 'Refresh audit log' : 'Load audit log'}</Button>}>
      {showAudit ? <AuditTable query={auditList} time={when} /> : null}
    </Panel>
  </div>
}

export function CreateReview({ session, onCreated, start = {} }: {
  session: OperatorSession; onCreated: (run: ReviewRun) => void
  /** Fields that are already known. A patch chooses the patch origin. */
  start?: Record<string, string>
}) {
  const [kind, setKind] = useState<Origin['kind']>(start.patch ? 'patch' : 'snapshots')
  const [fields, setFields] = useState<Record<string, string>>(start)
  const { projectId } = useProject()
  const snapshots = useQuery({ queryKey: [...keys.snapshotList(projectId), 'recent'], queryFn: ({ signal }) => listSnapshots(projectId, null, signal) })
  const [series, setSeries] = useState('')
  const [mode, setMode] = useState<MatcherMode | ''>('')
  const [problem, setProblem] = useState('')
  const create = useWrite((origin: Origin) => reviews.create(session, { origin, series: series.trim() || null, matcher_mode: mode || null }), {
    changed: [keys.paired(session.project, 'reviews')],
    onSuccess: run => onCreated(run),
  })
  const set = (name: string) => (event: { target: { value: string } }) => setFields(current => ({ ...current, [name]: event.target.value }))
  const value = (name: string) => (fields[name] ?? '').trim()

  function buildOrigin(): Origin | null {
    if (kind === 'snapshots') {
      if (!value('base') || !value('head')) { setProblem('Choose both snapshots.'); return null }
      return { kind, base: value('base'), head: value('head') }
    }
    if (kind === 'build') {
      if (!value('run') || !value('checkpoint')) { setProblem('Enter both the Build run ID and checkpoint digest.'); return null }
      return { kind, run: value('run'), checkpoint: value('checkpoint') }
    }
    if (kind === 'patch') {
      if (!value('base') || !(fields.patch ?? '').trim()) { setProblem('Choose the base snapshot and paste a patch.'); return null }
      return { kind, base: value('base'), patch: fields.patch ?? '' }
    }
    const pullNumber = Number(value('pull_number'))
    if (!value('connection') || !Number.isInteger(pullNumber) || pullNumber < 1 || !value('pull_request')) {
      setProblem('Enter connection, pull number and pull request attempt ID.'); return null
    }
    return {
      kind, connection: value('connection'), pull_number: pullNumber, pull_request: value('pull_request'),
      files: value('files').split(/[\s,]+/).filter(Boolean),
      base_snapshot: value('base_snapshot') || null, head_snapshot: value('head_snapshot') || null,
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault()
    setProblem('')
    const origin = buildOrigin()
    if (!origin) return
    create.mutate(origin)
  }

  const input = (name: string, label: string, extra: { required?: boolean; max?: number } = {}) =>
    <TextField key={name} label={label} evidence value={fields[name] ?? ''} onChange={set(name)} required={extra.required !== false} maxLength={extra.max ?? 200} />

  // The newest twenty can be picked. A snapshot that was handed over stays chosen.
  const snapshot = (name: string, label: string, required = true) => {
    const items = snapshots.data?.items ?? []
    const other = value(name) && !items.some(item => item.id === value(name))
    return <SelectField key={name} label={label} value={fields[name] ?? ''} required={required} onChange={set(name)}>
      <option value="">{required ? 'Choose a snapshot' : 'None'}</option>
      {items.map(item => <option key={item.id} value={item.id}>#{item.sequence}, {when(item.scan_completed_at)}</option>)}
      {other ? <option value={value(name)}>{value(name).slice(0, 8)}</option> : null}</SelectField>
  }

  return <Panel title="Create a review">
    <form className="form" onSubmit={submit}>
      <div className="form-row">
        <SelectField label="Origin" value={kind} onChange={event => { setKind(event.target.value as Origin['kind']); setProblem('') }}>
          <option value="snapshots">Two snapshots</option>
          <option value="build">Build checkpoint</option>
          <option value="patch">Patch over a snapshot</option>
          <option value="github_pr">GitHub pull request</option>
        </SelectField>
        <SelectField label="Matcher" value={mode} onChange={event => setMode(event.target.value as MatcherMode | '')}>
          <option value="">Server default</option>
          <option value="exact">Exact (baseline)</option>
          <option value="calibrated">Calibrated (edited moves)</option>
        </SelectField>
        <TextField label="Series" value={series} onChange={event => setSeries(event.target.value)} maxLength={200} hint="Optional, e.g. pr:42" />
      </div>
      <div className="form-row">
        {kind === 'snapshots' ? <>{snapshot('base', 'Base snapshot')}{snapshot('head', 'Head snapshot')}</> : null}
        {kind === 'build' ? <>{input('run', 'Build run', { max: 36 })}{input('checkpoint', 'Checkpoint digest', { max: 64 })}</> : null}
        {kind === 'patch' ? snapshot('base', 'Base snapshot') : null}
        {kind === 'github_pr' ? <>
          {input('connection', 'Connection', { max: 36 })}
          {input('pull_number', 'Pull number', { max: 10 })}
          {input('pull_request', 'github.pull_request attempt', { max: 36 })}
          {input('files', 'github.pull_request_files attempts', { max: 2000 })}
          {snapshot('base_snapshot', 'Base snapshot (optional)', false)}
          {snapshot('head_snapshot', 'Head snapshot (optional)', false)}
        </> : null}
      </div>
      {kind === 'patch' ? <TextArea label="Unified patch" evidence rows={5} value={fields.patch ?? ''} onChange={set('patch')} required /> : null}
      {problem ? <p role="alert" className="field-error">{problem}</p> : null}
      <WriteError error={create.error} title="The review could not be created." />
      <Button type="submit" variant="primary" busy={create.isPending}>Freeze and review</Button>
    </form>
  </Panel>
}

export function CoverageBadges({ coverage }: { coverage: Coverage }) {
  const semanticTone = coverage.analyzed === coverage.eligible ? 'ok' : 'warn'
  const caps = Array.isArray(coverage.caps_reached) ? coverage.caps_reached : []
  const unassessed = coverage.unassessed_paths ?? 0
  return <div className="g-badges" aria-label="Coverage">
    <StatusWord tone={coverage.manifest === 'complete' && !coverage.unknown_paths ? 'ok' : 'warn'}>
      manifest {coverage.manifest}{coverage.unknown_paths ? ', unknown paths' : ''}
    </StatusWord>
    <StatusWord tone={semanticTone}>
      semantic {coverage.analyzed}/{coverage.eligible} ({Math.round(coverage.semantic_ratio * 100)}%)
    </StatusWord>
    {unassessed > 0 ? <StatusWord tone="warn">{unassessed} unassessed {unassessed === 1 ? 'path' : 'paths'}</StatusWord> : null}
    <StatusWord tone={coverage.impact === 'complete' ? 'ok' : 'warn'}>
      impact {coverage.impact}{coverage.impact_frontier ? `, frontier ${coverage.impact_frontier}` : ''}
    </StatusWord>
    <StatusWord tone={coverage.execution === 'observed' ? 'ok' : 'none'}>
      execution {coverage.execution}
    </StatusWord>
    {caps.length ? <StatusWord tone="fail">caps {caps.join(', ')}</StatusWord> : null}
  </div>
}

function complete(coverage: Coverage): boolean {
  const caps = Array.isArray(coverage.caps_reached) ? coverage.caps_reached : []
  return coverage.manifest === 'complete' && !coverage.unknown_paths && !(coverage.unassessed_paths ?? 0)
    && coverage.analyzed === coverage.eligible && coverage.impact === 'complete' && caps.length === 0
}

const LIMIT_TEXT: Record<string, string> = {
  STATIC_RULES_ONLY: 'Static rules only; runtime behavior is not checked.',
  PRECISION_NOT_MEASURED: 'Review precision has not been measured on held-out changes.',
}

export function Outcome({ recommendation, coverage }: { recommendation: Recommendation; coverage: Coverage }) {
  const partial = !complete(coverage)
  const unassessed = coverage.unassessed_paths ?? 0
  const advisory = recommendation.enforcement === 'advisory'
  const wouldBlock = Array.isArray(recommendation.would_block) ? recommendation.would_block : []
  const withheld = Array.isArray(recommendation.withheld) ? recommendation.withheld : []
  const limits = Array.isArray(recommendation.limits) ? recommendation.limits : []
  const tone = recommendation.outcome === 'request_changes' ? 'fail'
    : recommendation.outcome === 'incomplete' || recommendation.outcome === 'comment' ? 'warn' : 'ok'

  return <div className="stack">
    {recommendation.outcome === 'no_blocking_findings' && partial ? (
      <p role="status" className="notice notice-warn">
        <strong>No blocking findings in the analyzed scope only.</strong>{' '}
        {unassessed > 0 ? `${unassessed} changed ${unassessed === 1 ? 'path was' : 'paths were'} not read by any detector. ` : ''}
        Coverage is partial, so clearance is withheld. This is not a clean result.
      </p>
    ) : (
      <p role="status">
        Outcome <StatusWord tone={tone}>{phrase(recommendation.outcome)}</StatusWord>, clearance{' '}
        <StatusWord tone={recommendation.clearance === 'cleared' && !partial ? 'ok' : 'none'}>{partial ? 'withheld' : recommendation.clearance}</StatusWord>
        {unassessed > 0 ? <>, <StatusWord tone="warn">{unassessed} unassessed {unassessed === 1 ? 'path' : 'paths'}</StatusWord></> : null}
        {advisory ? <>, <StatusWord tone="none">Advisory only</StatusWord></> : null}
        {withheld.length ? <span className="muted">, withheld: {withheld.join(', ')}</span> : null}
      </p>
    )}
    {advisory && wouldBlock.length > 0 ? (
      <p className="notice">
        <strong>Advisory mode:</strong> a blocking policy would have blocked {wouldBlock.length} finding{wouldBlock.length === 1 ? '' : 's'}, but reviews are advisory and do not block.
      </p>
    ) : null}
    {limits.length > 0 ? <ul className="plain-list muted">{limits.map(code => <li key={code}>{LIMIT_TEXT[code] ?? phrase(code)}</li>)}</ul> : null}
  </div>
}

export function ReviewDetail({ session, id }: { session: OperatorSession; id: string }) {
  const run = useQuery({ queryKey: keys.paired(session.project, 'reviews', 'get', id), queryFn: () => reviews.get(session, id) })
  if (run.isPending) return <Loading>Loading review…</Loading>
  if (run.error || !run.data) return <ErrorNotice error={run.error} onRetry={() => void run.refetch()} />
  const r = run.data
  const gaps = [...(Array.isArray(r.comparison?.gaps) ? r.comparison.gaps : []), ...(Array.isArray(r.gaps) ? r.gaps : [])]
  const unevaluated = Object.entries(r.evaluated ?? {}).filter(([, value]) => value !== 'evaluated')
  return <div className="stack">
    <Panel title={<>Review <code>{r.id.slice(0, 12)}</code>, {phrase(r.origin)}</>}>
      <div className="stack">
        <CoverageBadges coverage={r.coverage} />
        <Outcome recommendation={r.recommendation} coverage={r.coverage} />
        <div className="muted">
          Matcher <code>{r.matcher_mode}</code>, comparison <Digest value={r.comparison.digest} label="comparison digest" />
          {r.comparison.metadata_only ? ', metadata only' : ''}
          {!r.comparison.introduction_claims ? ', baseline unavailable (introduction not claimed)' : ''}
          {', '}model pass {r.model_pass}
        </div>
        {gaps.length ? <p className="muted">Gaps: {gaps.join(', ')}</p> : null}
        {r.coverage.continuation ? <p className="muted">More paths remain. Continue with the next slice of this frozen comparison from the CLI (<code>--cursor</code>).</p> : null}
        {unevaluated.length ? <details><summary>Rules not evaluated ({unevaluated.length})</summary>
          <ul>{unevaluated.map(([rule, reason]) => <li key={rule}><code>{rule}</code>: {reason}</li>)}</ul>
        </details> : null}
      </div>
    </Panel>
    <Paths session={session} id={id} />
    <Matches session={session} id={id} />
    <Findings session={session} id={id} />
    <Publications session={session} review={r} onChanged={() => void run.refetch()} />
  </div>
}

function Paths({ session, id }: { session: OperatorSession; id: string }) {
  const [status, setStatus] = useState<PathStatus | ''>('')
  const rows = useQuery({ queryKey: keys.paired(session.project, 'reviews', 'paths', id, status), queryFn: () => reviews.paths(session, id, status) })
  const items = rows.data?.items ?? []
  return <Panel title="Changed paths" actions={
    <SelectField label="Status" value={status} onChange={event => setStatus(event.target.value as PathStatus | '')}>
      <option value="">All</option>{PATH_STATUSES.map(item => <option key={item} value={item}>{item}</option>)}
    </SelectField>
  }>
    {rows.isPending ? <Loading>Loading paths…</Loading> : rows.error ? <ErrorNotice error={rows.error} onRetry={() => void rows.refetch()} /> : (
      <DataTable caption="Changed paths in this comparison" rows={items} rowKey={item => String(item.ordinal)} empty="No paths match this filter." columns={[
        { id: 'path', header: 'Path', cell: item => <code>{item.previous_path ? `${item.previous_path} → ` : ''}{item.path}</code> },
        { id: 'change', header: 'Change', cell: item => item.change },
        { id: 'status', header: 'Status', cell: item => item.status },
        { id: 'eligibility', header: 'Eligibility', cell: item => <>{item.eligibility}{item.gap_reason ? <span className="muted">, {item.gap_reason}</span> : null}</> },
        { id: 'parse', header: 'Parse', cell: item => item.parse_status },
        { id: 'proof', header: 'Proof coverage', cell: item => <StatusWord tone={item.proof_coverage === 'analyzed' ? 'ok' : item.proof_coverage === 'not_applicable' ? 'none' : 'warn'}>{item.proof_coverage}</StatusWord> },
      ]} />
    )}
    {rows.data?.after !== null && rows.data?.after !== undefined ? <p className="muted">More rows exist beyond this page.</p> : null}
  </Panel>
}

const UNCERTAIN = new Set(['ambiguous', 'split', 'merged', 'copied'])

function Matches({ session, id }: { session: OperatorSession; id: string }) {
  const data = useQuery({
    queryKey: keys.paired(session.project, 'reviews', 'matches', id),
    queryFn: async () => {
      const [matches, base, head] = await Promise.all([reviews.matches(session, id), reviews.declarations(session, id, 'base'), reviews.declarations(session, id, 'head')])
      const names = new Map([...base.items, ...head.items].map(item => [item.key, item.qualified_name] as const))
      return { matches, names }
    },
  })
  if (data.isPending) return <Loading>Loading declaration matches…</Loading>
  if (data.error || !data.data) return <ErrorNotice error={data.error} onRetry={() => void data.refetch()} />
  const { matches, names } = data.data
  const name = (key: string | null) => key ? names.get(key) ?? key.slice(0, 12) + '…' : '—'
  const paired = matches.items.filter(item => item.base && item.head && !UNCERTAIN.has(item.kind))
  const uncertain = matches.items.filter(item => UNCERTAIN.has(item.kind) || (!(item.base && item.head) && item.candidates.length))
  const columns = [
    { id: 'kind', header: 'Kind', cell: (item: DeclarationMatch) => item.kind },
    { id: 'base', header: 'Base', cell: (item: DeclarationMatch) => <code>{name(item.base)}</code> },
    { id: 'head', header: 'Head', cell: (item: DeclarationMatch) => <code>{name(item.head)}</code> },
    { id: 'confidence', header: 'Confidence', cell: (item: DeclarationMatch) => <StatusWord tone={item.confidence === 'exact' ? 'ok' : item.confidence === 'heuristic' ? 'warn' : 'none'}>{item.confidence}</StatusWord> },
    { id: 'score', header: 'Score', cell: (item: DeclarationMatch) => <>{item.score !== null ? item.score.toFixed(2) : '—'}{item.lead !== null ? ` (lead ${item.lead.toFixed(2)})` : ''}</> },
    { id: 'candidates', header: 'Candidates', cell: (item: DeclarationMatch) => item.candidates.length ? item.candidates.map(c => `${name(c.key)} ${c.score.toFixed(2)}`).join('; ') : '—' },
  ]
  return <Panel title="Declarations and matches">
    <p className="muted">{matches.note} Heuristic (calibrated) matches never transfer history or exceptions.</p>
    <DataTable caption={`Paired (${paired.length})`} rows={paired} rowKey={item => String(item.ordinal)} empty="No paired declarations." columns={columns} />
    <DataTable caption={`Ambiguous or uncertain (${uncertain.length})`} rows={uncertain} rowKey={item => String(item.ordinal)} empty="No ambiguous candidates." columns={columns} />
    {matches.after !== null ? <p className="muted">More matches exist beyond this page.</p> : null}
  </Panel>
}

function Findings({ session, id }: { session: OperatorSession; id: string }) {
  const [unsupported, setUnsupported] = useState(false)
  const data = useQuery({ queryKey: keys.paired(session.project, 'reviews', 'findings', id, unsupported), queryFn: () => reviews.findings(session, id, unsupported) })
  const items: Finding[] = data.data?.items ?? []
  return <Panel title="Findings" actions={
    <label className="check"><input type="checkbox" checked={unsupported} onChange={event => setUnsupported(event.target.checked)} /> Include unsupported (omitted) claims</label>
  }>
    <p className="muted">Proof classes are review-local adjudications (demonstrated, supported risk, unresolved or conflicting, unsupported). They are not Knowledge claims and never enter <code>claims.v1</code>.</p>
    {data.isPending ? <Loading>Loading findings…</Loading> : data.error ? <ErrorNotice error={data.error} onRetry={() => void data.refetch()} /> : !items.length ? <p className="muted">No findings in the analyzed scope.</p> : (
      <ul className="g-list">{items.map(item => {
        const anchor = item.after ?? item.before
        const counter = Array.isArray(item.counterevidence) ? item.counterevidence : []
        const uncertainty = Array.isArray(item.uncertainty) ? item.uncertainty : []
        return <li key={item.id} className="stack">
          <div className="g-badges">
            <StatusWord tone={item.severity === 'critical' || item.severity === 'high' ? 'fail' : 'warn'}>{item.severity}</StatusWord>
            <strong><code>{item.rule}</code></strong>
            <StatusWord tone={item.evidence_class === 'demonstrated' ? 'fail' : item.evidence_class === 'supported_risk' ? 'warn' : 'none'}>{phrase(item.evidence_class)}</StatusWord>
            <span className="muted">match <code>{item.match_confidence}</code>, history <code>{item.history}</code>, {item.introduced}</span>
            {item.decision ? <StatusWord tone={item.decision.disposition === 'blocking' ? 'fail' : 'none'}>{phrase(item.decision.disposition)}</StatusWord> : null}
          </div>
          {anchor ? <p className="muted"><code>{anchor.path}{anchor.line ? `:${anchor.line}` : ''}</code></p> : null}
          <p>{item.observed}</p>
          <p className="muted">Expected: {item.expected}</p>
          {counter.length ? <p className="muted">Counterevidence ({counter.length}): {counter.map(c => c.kind).join(', ')}</p> : null}
          {uncertainty.length ? <p className="muted">Uncertainty: {uncertainty.join(', ')}</p> : null}
          <details><summary>Correction and verification</summary><p>{item.correction}</p><p>{item.verification}</p><p className="muted">Finding ID <code>{item.id}</code>, independent roots {item.independent_roots}</p></details>
        </li>
      })}</ul>
    )}
  </Panel>
}

function PublicationState({ item }: { item: Publication }) {
  if (item.state === 'published_stale') return <StatusWord tone="warn">published to an older head (stale) — head moved to {item.observed_head?.slice(0, 12) ?? 'unknown'}</StatusWord>
  if (item.state === 'delivery_unknown') return <StatusWord tone="fail">delivery unknown — reconcile attempt {item.external_attempt ?? '—'}</StatusWord>
  return <StatusWord tone={item.state === 'published' ? 'ok' : item.state === 'previewed' ? 'warn' : 'none'}>{item.state}</StatusWord>
}

function publicationErrorTitle(error: unknown): string | undefined {
  return error instanceof ApiError && error.code === 'REVIEW_ADVISORY_MODE_NEVER_BLOCKS'
    ? 'Reviews are advisory and cannot publish or approve REQUEST_CHANGES.'
    : undefined
}

function Publications({ session, review, onChanged }: { session: OperatorSession; review: ReviewRun; onChanged: () => void }) {
  const [event, setEvent] = useState<'COMMENT' | 'REQUEST_CHANGES'>('COMMENT')
  const [preview, setPreview] = useState<Publication | null>(null)
  const [reviewing, setReviewing] = useState<Publication | null>(null)
  const advisory = review.recommendation?.enforcement !== 'enforced'
  const create = useWrite(() => reviews.previewPublication(session, review.id, event, null), {
    changed: [keys.paired(session.project, 'reviews')], onSuccess: done => { setPreview(done); onChanged() },
  })
  const approve = useWrite((item: Publication) => reviews.approvePublication(session, item.id, item.digest, item.revision), {
    changed: [keys.paired(session.project, 'reviews')], onSuccess: done => { setReviewing(null); setPreview(done); onChanged() },
  })
  const reconcile = useWrite((item: Publication) => reviews.reconcilePublication(session, item.id, item.revision), {
    changed: [keys.paired(session.project, 'reviews')], onSuccess: done => { setPreview(done); onChanged() },
  })
  if (review.origin !== 'github_pr') return null
  const busy = create.isPending || approve.isPending || reconcile.isPending
  const items = [...(preview ? [preview] : []), ...(review.publications ?? []).filter(item => item.id !== preview?.id)]
  const failure = create.error ?? reconcile.error
  return <Panel title="Commit-pinned publication">
    <p className="muted">
      A publication is pinned to the reviewed commit. If the pull request head moves before delivery it is recorded as <code>published_stale</code>; an unconfirmed send is <code>delivery_unknown</code> and must be reconciled, never resent. <code>APPROVE</code> is never offered.
      {advisory ? ' Only COMMENT can be published while reviews are advisory.' : ''}
    </p>
    <div className="g-actions">
      <SelectField label="Event" value={event} onChange={item => setEvent(item.target.value as 'COMMENT' | 'REQUEST_CHANGES')}>
        <option value="COMMENT">COMMENT</option>
        {!advisory ? <option value="REQUEST_CHANGES">REQUEST_CHANGES</option> : null}
      </SelectField>
      <Button busy={create.isPending} disabled={busy} onClick={() => create.mutate(undefined)}>Preview publication</Button>
    </div>
    <WriteError error={failure} title={publicationErrorTitle(failure)} />
    {items.length ? <ul className="g-list">{items.map(item => <li key={item.id} className="stack">
      <p>{item.repository}#{item.pull_number} @ <code>{item.commit.slice(0, 12)}</code>, {item.event}, <PublicationState item={item} /></p>
      <div className="muted">Digest <Digest value={item.digest} label="publication digest" />, {item.findings.length} finding(s), head clearance {item.current_head_clearance}{item.code ? `, ${item.code}` : ''}</div>
      {item.body ? <Raw label="Exact body" value={item.body} /> : null}
      <div className="g-actions">
        {item.state === 'previewed' ? <Button disabled={busy} onClick={() => setReviewing(item)}>Review exact digest</Button> : null}
        {item.state === 'delivery_unknown' ? <Button busy={reconcile.isPending} disabled={busy} onClick={() => reconcile.mutate(item)}>Reconcile</Button> : null}
      </div>
    </li>)}</ul> : <p className="muted">No publications for this review.</p>}
    {reviewing && approve.error && publicationErrorTitle(approve.error) ? (
      <p className="notice notice-warn" role="alert">{publicationErrorTitle(approve.error)}</p>
    ) : null}
    <ApprovalSheet request={reviewing ? {
      title: 'Publish this review', digest: reviewing.digest,
      effect: <p>Sends this {reviewing.event} comment to {reviewing.repository}#{reviewing.pull_number} pinned at <code>{reviewing.commit.slice(0, 12)}</code>.</p>,
      scope: [
        { label: 'Event', value: reviewing.event },
        { label: 'Findings', value: reviewing.findings.length },
        { label: 'Body', value: reviewing.body ? <Raw label="Exact body" value={reviewing.body} /> : 'No body text returned' },
      ],
      notProven: ['That the pull request head has not moved before delivery.', 'That remote delivery will succeed without reconciliation.'],
    } : null} approveLabel="Approve and publish" busy={approve.isPending} error={approve.error} onClose={() => { approve.reset(); setReviewing(null) }}
      onApprove={digest => { if (reviewing && digest === reviewing.digest) approve.mutate(reviewing) }} />
  </Panel>
}

function Policies({ session }: { session: OperatorSession }) {
  const data = useQuery({
    queryKey: keys.paired(session.project, 'reviews', 'policies'),
    queryFn: async () => {
      const [list, active] = await Promise.all([reviews.policies(session), reviews.activePolicy(session)])
      return { list, active: active.active }
    },
  })
  const [draft, setDraft] = useState('{\n  "enabled_rules": ["api.removed_declaration"],\n  "reason": "Describe why this policy applies."\n}')
  const [dryRun, setDryRun] = useState<Json | null>(null)
  const [parseError, setParseError] = useState('')
  const [cli, setCli] = useState('')
  const propose = useWrite((body: Json) => reviews.proposePolicy(session, body), { changed: [keys.paired(session.project, 'reviews', 'policies')] })
  const preview = useWrite((item: Policy) => reviews.previewPolicy(session, item.id), { changed: [], onSuccess: done => setDryRun(done) })
  const activate = useWrite((item: Policy) => reviews.activatePolicy(session, item.id, item.digest, item.record_revision), { changed: [keys.paired(session.project, 'reviews', 'policies')] })
  const busy = propose.isPending || preview.isPending || activate.isPending

  function submit(event: FormEvent) {
    event.preventDefault()
    let body: Json
    try { body = JSON.parse(draft) as Json } catch { setParseError('The policy body must be JSON.'); return }
    setParseError('')
    propose.mutate(body)
  }

  const items = data.data?.list.items ?? []
  return <Panel title="Review policy">
    {data.isPending ? <Loading>Loading policies…</Loading> : data.error ? <ErrorNotice error={data.error} onRetry={() => void data.refetch()} /> : (
      <div className="row">Active: {data.data?.active ? <>revision {data.data.active.revision} <Digest value={data.data.active.digest} label="active policy digest" /></> : <span className="muted">none (the BuildLens proposed default applies)</span>}</div>
    )}
    {items.length ? <ul className="g-list">{items.map(item => <li key={item.id} className="stack">
      <div className="row">Revision {item.revision}, <StatusWord tone={item.state === 'active' ? 'ok' : item.state === 'proposed' ? 'warn' : 'none'}>{item.state}</StatusWord>, by {item.author}, digest <Digest value={item.digest} label="policy digest" /></div>
      <div className="g-actions">
        <Button disabled={busy} busy={preview.isPending} onClick={() => preview.mutate(item)}>Dry-run preview</Button>
        {item.state === 'proposed' ? <Button disabled={busy} onClick={() => {
          setCli(`buildlens review policy activate ${session.project} ${item.id} --digest ${item.digest} --revision ${item.record_revision} --request {request} --confirmation {digest}`)
          activate.mutate(item)
        }}>Show terminal command for activation</Button> : null}
      </div>
    </li>)}</ul> : null}
    {dryRun ? <Raw label="Dry run (historical verdicts are not modified)" value={dryRun} /> : null}
    <form className="form" onSubmit={submit}>
      <TextArea label="Propose a policy revision (review-policy.v1 JSON)" evidence rows={6} value={draft} onChange={event => setDraft(event.target.value)} />
      {parseError ? <p role="alert" className="field-error">{parseError}</p> : null}
      <Button type="submit" busy={propose.isPending} disabled={busy}>Propose</Button>
    </form>
    <WriteError error={propose.error ?? preview.error ?? activate.error} cli={cli} />
  </Panel>
}

function Exceptions({ session }: { session: OperatorSession }) {
  const data = useQuery({ queryKey: keys.paired(session.project, 'reviews', 'exceptions'), queryFn: () => reviews.exceptions(session) })
  const [finding, setFinding] = useState('')
  const [reason, setReason] = useState('')
  const [expires, setExpires] = useState('')
  const [cli, setCli] = useState('')
  const propose = useWrite(() => reviews.proposeException(session, finding.trim(), reason.trim(), new Date(expires).toISOString()), {
    changed: [keys.paired(session.project, 'reviews', 'exceptions')],
  })
  const activate = useWrite((item: { id: string; digest: string; record_revision: number }) =>
    reviews.activateException(session, item.id, item.digest, item.record_revision), { changed: [keys.paired(session.project, 'reviews', 'exceptions')] })
  const busy = propose.isPending || activate.isPending
  const items = data.data?.items ?? []

  return <Panel title="Exceptions">
    <p className="muted">An exception is scoped to one cause fingerprint and rule under the active policy, expires, and is approved only from a terminal.</p>
    {data.isPending ? <Loading>Loading exceptions…</Loading> : data.error ? <ErrorNotice error={data.error} onRetry={() => void data.refetch()} /> : !items.length ? <p className="muted">No exceptions.</p> : (
      <ul className="g-list">{items.map(item => <li key={item.id} className="stack">
        <p><code>{item.rule}</code>, <StatusWord tone={item.in_force ? 'warn' : 'none'}>{item.state}{item.in_force ? ', in force' : ''}</StatusWord>, expires {when(item.expires_at)}</p>
        <div className="muted">{item.reason}, owner {item.owner}, digest <Digest value={item.digest} label="exception digest" /></div>
        {item.state === 'proposed' ? <Button disabled={busy} onClick={() => {
          setCli(`buildlens review exception approve ${session.project} ${item.id} --digest ${item.digest} --revision ${item.record_revision} --request {request} --confirmation {digest}`)
          activate.mutate(item)
        }}>Show terminal command for approval</Button> : null}
      </li>)}</ul>
    )}
    <form className="form" onSubmit={event => { event.preventDefault(); propose.mutate(undefined) }}>
      <div className="form-row">
        <TextField label="Finding ID" evidence value={finding} onChange={event => setFinding(event.target.value)} required maxLength={36} />
        <TextField label="Reason" value={reason} onChange={event => setReason(event.target.value)} required maxLength={400} />
        <TextField label="Expires at" type="datetime-local" value={expires} onChange={event => setExpires(event.target.value)} required />
      </div>
      <Button type="submit" busy={propose.isPending} disabled={busy}>Propose exception</Button>
    </form>
    <WriteError error={propose.error ?? activate.error} cli={cli} />
  </Panel>
}
