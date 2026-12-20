import { StrategyReview } from '../knowledge/StrategyReview'
import { useState } from 'react'
import type { FormEvent } from 'react'
import { Link, useSearchParams } from 'react-router'
import { listProjects } from '../../api/projects'
import { latestSnapshot } from '../../api/snapshots'
import { createPlan, exportRevision, getPlan, getPlanHistory, getPlans, getRevision, planAction, verifyRevision } from '../../api/planning'
import type { Family, Intent, PlanState, Preview, Requirement, Retained } from '../../api/planning'
import { useLatestRequest, useRequest } from '../architecture/useRequest'
import { PlanDocument } from './PlanDocument'
import { PlanEvidence } from './PlanEvidence'

const families: Family[] = ['interface', 'api', 'database', 'architecture', 'security', 'other']

function requirements(text: string, prefix: string): Requirement[] {
  return text.split('\n').map(line => line.trim()).filter(Boolean).map(line => {
    const [tag, ...rest] = line.split('|')
    const family = families.find(value => value === tag.trim())
    return { text: family && rest.length ? rest.join('|').trim() : line,
      family: family ?? 'other', id: `${prefix}-${crypto.randomUUID()}`, hard: true }
  })
}

function ExistingRequirements({ items, change }: {
  items: Requirement[]; change: (items: Requirement[]) => void
}) {
  return items.map(item => (
    <fieldset key={item.id}>
      <legend>{item.family} · {item.id}</legend>
      <label>Requirement text<textarea value={item.text} rows={2}
        onChange={event => change(items.map(current => current.id === item.id
          ? { ...current, text: event.target.value } : current))} /></label>
      <label><input type="checkbox" checked={item.hard}
        onChange={event => change(items.map(current => current.id === item.id
          ? { ...current, hard: event.target.checked } : current))} /> Required</label>
      <button type="button" onClick={() => change(items.filter(current => current.id !== item.id))}>Remove</button>
    </fieldset>
  ))
}

function NewPlan({ project, snapshot, previous, save }: {
  project: string; snapshot: string; previous?: Intent
  save: (intent: Intent, signal: AbortSignal) => Promise<PlanState>
}) {
  const [objective, setObjective] = useState(previous?.objective ?? '')
  const [priorRequirements, setPriorRequirements] = useState(previous?.requirements ?? [])
  const [priorConstraints, setPriorConstraints] = useState(previous?.constraints ?? [])
  const [required, setRequired] = useState('')
  const [constraints, setConstraints] = useState('')
  const [paths, setPaths] = useState(previous?.locators.join('\n') ?? '')
  const [symbols, setSymbols] = useState(previous?.symbols.join('\n') ?? '')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const latest = useLatestRequest()
  function submit(event: FormEvent) {
    event.preventDefault()
    setError('')
    const nextRequirements = [...priorRequirements, ...requirements(required, 'requirement')]
    const nextConstraints = [...priorConstraints, ...requirements(constraints, 'constraint')]
    if (nextRequirements.length > 24 || nextConstraints.length > 24) {
      setError('Enter at most 24 requirements and 24 constraints.')
      return
    }
    setBusy(true)
    const lines = (text: string) => text.split('\n').map(item => item.trim()).filter(Boolean).slice(0, 8)
    void latest.run(signal => save({
      ...previous, objective: objective.trim(), snapshot_id: snapshot,
      requirements: nextRequirements, constraints: nextConstraints,
      locators: lines(paths), symbols: lines(symbols),
    }, signal), () => setBusy(false), reason => { setBusy(false); setError(String(reason)) })
  }
  return <form className="card plan-form" onSubmit={submit}>
    <h2>{previous ? 'Revise objective and constraints' : 'New engineering plan'}</h2>
    <label>Engineering objective
      <textarea required minLength={5} maxLength={4000} rows={3} value={objective}
        onChange={event => setObjective(event.target.value)} />
    </label>
    <details>
      <summary>Requirements, constraints, and repository anchors</summary>
      <div className="plan-form-grid">
        <ExistingRequirements items={priorRequirements} change={setPriorRequirements} />
        <ExistingRequirements items={priorConstraints} change={setPriorConstraints} />
        <label>{previous ? 'Add requirements' : 'Requirements'}
          <textarea rows={3} value={required} onChange={event => setRequired(event.target.value)}
            placeholder="api | Keep existing clients compatible" />
        </label>
        <label>{previous ? 'Add constraints' : 'Constraints'}
          <textarea rows={3} value={constraints} onChange={event => setConstraints(event.target.value)}
            placeholder="architecture | Keep domain code independent of persistence" />
        </label>
        <label>Repository paths, one per line
          <textarea rows={2} value={paths} onChange={event => setPaths(event.target.value)} />
        </label>
        <label>Symbol names, one per line
          <textarea rows={2} value={symbols} onChange={event => setSymbols(event.target.value)} />
        </label>
      </div>
    </details>
    <button disabled={busy || !project || !snapshot}>{busy ? 'Saving…' : previous ? 'Create revision draft' : 'Create plan'}</button>
    {error && <p role="alert">{error}</p>}
  </form>
}

function markdown(value: string): string {
  return value.replace(/[\p{P}\p{S}]/gu, char => `&#${char.codePointAt(0)};`).replace(/\s+/g, ' ')
}

function exportMarkdown(retained: Retained) {
  const revision = retained.revision
  const lines = [
    '# ' + markdown(revision.intent.objective), '', `Revision ${revision.id}`, `Digest ${retained.digest}`, '',
    `Completeness ${revision.completeness} · Analytical validity ${revision.analytical_validity}`,
    `Freshness ${retained.freshness} · Approval ${retained.approval} · Evidence ${retained.evidence_verification}`,
    '', '## Requirements and constraints', '',
    ...[...revision.intent.requirements, ...revision.intent.constraints].map(item =>
      `- ${markdown(item.text)} (${item.hard ? 'required' : 'preference'})`),
    '', '## Strategies', '', ...revision.draft.strategies.flatMap(strategy => [
      `### ${markdown(strategy.title)}${strategy.id === revision.draft.recommended ? ' · Proposed recommendation' : ''}`,
      '', markdown(strategy.rationale), '',
      ...strategy.tradeoffs.map(item => `- Tradeoff · ${markdown(item)}`),
      ...strategy.changes.map(item => `- Change · ${markdown(item.target)} · ${markdown(item.description)}`),
      ...strategy.risks.map(item => `- Risk · ${markdown(item.title)} · ${markdown(item.consequence)} · ${markdown(item.uncertainty)}`),
      ...strategy.decisions.map(item => `- Decision · ${markdown(item.question)} · ${markdown(item.consequence)}`),
      ...strategy.tasks.flatMap(task => [`- ${markdown(task.title)} (${task.phase})`,
        ...task.prerequisites.map(item => `  - ${item.kind} prerequisite · ${markdown(item.task)} · ${markdown(item.reason)}`),
        ...(task.verification ?? []).map(item =>
          `  - Verify ${markdown(item.target)} · ${markdown(item.input)} · ${markdown(item.expected)}`),
      ]), '',
    ]),
    ...revision.draft.decisions.map(item => `- Decision · ${markdown(item.question)} · ${markdown(item.consequence)}`),
    ...revision.draft.assumptions.map(item => `- Assumption · ${markdown(item)}`),
    '## Verification obligations', '',
    ...revision.obligations.map(item =>
      `- ${markdown(item.target)} · ${markdown(item.setup)} ${markdown(item.assertion)} (${item.status})`),
    '', '## Evidence', '',
    ...revision.evidence.map(item => `- ${item.id} · ${markdown(item.locator ?? item.key)} · ${item.replay}`),
    '', '## Coverage', '', ...revision.gaps.map(gap => `- ${markdown(gap)}`),
  ]
  download(new Blob([lines.join('\n')], { type: 'text/markdown;charset=utf-8' }), revision.id, 'md')
}

function download(file: Blob, revision: string, format: 'json' | 'md') {
  const url = URL.createObjectURL(file)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `buildlens-plan-${revision}.${format}`
  anchor.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function Workspace({ project, id, snapshot, revision, change }: {
  project: string; id: string; snapshot: string; revision: string; change: (value: string) => void
}) {
  const [refresh, setRefresh] = useState(0)
  const [preview, setPreview] = useState<Preview | null>(null)
  const [verification, setVerification] = useState<Retained | null>(null)
  const [error, setError] = useState('')
  const [selected, setSelected] = useState('')
  const [working, setWorking] = useState('')
  const [revise, setRevise] = useState(false)
  const [draft, setDraft] = useState('')
  const [prepareCandidate, setPrepareCandidate] = useState(false)
  const run = useLatestRequest()
  const cancel = useLatestRequest()
  const current = useRequest(signal => getPlan(project, id, signal), [project, id, refresh])
  const history = useRequest(signal => getPlanHistory(project, id, signal), [project, id, refresh])
  const kept = useRequest(signal => revision ? getRevision(project, id, revision, signal) : Promise.resolve(null),
    [project, id, revision, refresh])
  const retained = kept.value
  const content = revision ? retained?.revision : current.value
  const state = current.value

  function act<T>(name: string, data: object, done?: (result: T) => void) {
    setError('')
    setWorking(name)
    void run.run(signal => planAction<T>(project, id, name, data, signal), result => {
      setWorking('')
      setRefresh(value => value + 1)
      done?.(result)
    }, reason => { setWorking(''); setError(String(reason)); setRefresh(value => value + 1) })
  }

  return <>
    <section className="card plan-toolbar" aria-label="Plan actions">
      <label>Revision
        <select value={revision} onChange={event => change(event.target.value)}>
          <option value="">Working plan</option>
          {history.value?.map(item => <option key={item.id} value={item.id}>
            {new Date(item.created_at).toLocaleString()} · {item.digest.slice(0, 8)}
          </option>)}
        </select>
      </label>
      {retained && <>
        <StrategyReview key={revision} project={project} plan={id} retained={retained} />
        <Link to={`/explain?project=${project}&kind=plan&parent=${id}&run=${revision}`}>Explain this revision</Link>
        <button type="button" disabled={Boolean(working)} onClick={() => {
          setWorking('verify')
          setError('')
          void run.run(signal => verifyRevision(project, id, revision, signal), value => {
            setWorking('')
            setVerification(value)
          }, reason => { setWorking(''); setError(String(reason)) })
        }}>Verify retained evidence</button>
        <button type="button" onClick={() => setRevise(value => !value)}>Revise from this plan</button>
        <button type="button" disabled={Boolean(working)} onClick={() => {
          setError('')
          void run.run(signal => exportRevision(project, id, revision, signal),
            value => download(value, revision, 'json'), reason => setError(String(reason)))
        }}>Export JSON</button>
        <button type="button" onClick={() => exportMarkdown(retained)}>Export Markdown</button>
      </>}
      {!revision && state?.status === 'new' &&
        <button type="button" disabled={Boolean(working)} onClick={() => act('prepare', {})}>Prepare evidence</button>}
      {!revision && state && ['prepared', 'draft', 'awaiting_outbound'].includes(state.status) && <>
        {state.provider_enabled && state.provider_activity.length < 2 && <button type="button" disabled={Boolean(working)}
          onClick={() => act<Preview>('preview', {}, setPreview)}>Preview provider request</button>}
        <button type="button" disabled={Boolean(working)}
          onClick={() => act<Retained>('publish', {}, value => change(value.revision.id))}>Publish revision</button>
      </>}
      {!revision && (working || state?.active) && working !== 'publish' &&
        <button type="button" onClick={() => {
          void cancel.run(signal => planAction(project, id, 'cancel', {}, signal), () => {
            run.cancel()
            setWorking('')
            setPreview(null)
            setRefresh(value => value + 1)
          }, reason => setError(String(reason)))
        }}>Cancel work</button>}
      {working && <span role="status">Working…</span>}
    </section>
    {(error || kept.error || current.error || history.error) &&
      <p role="alert">{error || kept.error || current.error || history.error}</p>}
    {verification && <section className="card" aria-label="Evidence verification result">
      <p role="status">{verification.evidence_verification.replaceAll('_', ' ')}</p>
      {verification.verification_gaps?.length ? <ul>
        {verification.verification_gaps.map(gap => <li key={gap}>{gap.replaceAll('_', ' ').toLowerCase()}</li>)}
      </ul> : null}
    </section>}
    {retained && revise && <NewPlan key={retained.revision.id} project={project}
      snapshot={snapshot || retained.revision.intent.snapshot_id} previous={retained.revision.intent}
      save={async (intent, signal) => {
        const next = await planAction<PlanState>(project, id, 'revise', {
          intent, parent: retained.revision.id, request_id: crypto.randomUUID(),
        }, signal)
        setRevise(false)
        setRefresh(value => value + 1)
        change('')
        return next
      }} />}
    {!revision && state?.status && <p className="note" role="status">{state.status.replaceAll('_', ' ')}</p>}
    {!revision && preview && state?.status === 'awaiting_outbound' && <section className="card">
      <h2>Authorize provider disclosure</h2>
      <p>{preview.provider} · {preview.model} · {preview.destination}</p>
      <details><summary>Exact outbound package</summary><pre className="plan-code">{preview.canonical}</pre></details>
      <button type="button" disabled={Boolean(working)} onClick={() => {
        act('generate', { digest: preview.digest }, () => setPreview(null))
      }}>Authorize and generate</button>
    </section>}
    {!revision && state && ['prepared', 'draft', 'awaiting_outbound'].includes(state.status) && <details className="card">
      <summary>Supply a structured draft</summary>
      <label>Planning draft JSON<textarea rows={6} value={draft} onChange={event => setDraft(event.target.value)} /></label>
      <button type="button" disabled={!draft || Boolean(working)} onClick={() => {
        try { act('draft', JSON.parse(draft), () => setDraft('')) }
        catch { setError('Enter a valid planning draft JSON object.') }
      }}>Validate draft</button>
    </details>}
    {!revision && state?.candidates.map(candidate => <section key={candidate.id} className="card">
      <h2>Candidate impact</h2>
      <p>{candidate.strategy} · {candidate.locator} · {candidate.status}</p>
      <pre className="plan-code">{JSON.stringify({ operations: candidate.operations, baseline: candidate.baseline }, null, 2)}</pre>
      {candidate.status === 'pending' && <>
        <label className="plan-inline"><input type="checkbox" checked={prepareCandidate}
          onChange={event => setPrepareCandidate(event.target.checked)} />Prepare this file if needed</label>
        <button type="button" disabled={Boolean(working)}
          onClick={() => act(`candidates/${candidate.id}/confirm`, {
            digest: candidate.digest, prepare: prepareCandidate,
          })}>Confirm exact hypothesis</button>
      </>}
      {candidate.reason && <p>{candidate.reason}</p>}
      {candidate.result && <p>Retained Impact report <code>{candidate.result}</code></p>}
    </section>)}
    {content && <div className="plan-columns">
      <PlanDocument content={content} retained={retained} inspect={setSelected} />
      <PlanEvidence project={project} content={content} selected={selected} select={setSelected} />
    </div>}
  </>
}

export function PlanPage() {
  const [params, setParams] = useSearchParams()
  const projects = useRequest(signal => listProjects(signal), [])
  const project = params.get('project') || projects.value?.[0]?.id || ''
  const plan = params.get('plan') ?? ''
  const revision = params.get('revision') ?? ''
  const latest = useRequest(signal => project ? latestSnapshot(project, signal) : Promise.resolve(null), [project])
  const plans = useRequest(signal => project ? getPlans(project, signal) : Promise.resolve([]), [project, plan])
  const snapshot = params.get('snapshot') || latest.value?.id || ''
  const scope = (values: Record<string, string>) => setParams(new URLSearchParams(values))
  return <main className="shell plan-shell">
    <header className="plan-hero">
      <nav className="app-nav" aria-label="BuildLens"><Link to="/">BuildLens</Link> <Link to="/architecture">Architecture</Link>
        <Link to="/flows">Flow traces</Link> <Link to="/impact">Engineering impact</Link></nav>
      <h1>Engineering plans</h1>
      <p className="subtitle">Plan a change against repository evidence, compatibility constraints, and verification obligations.</p>
    </header>
    <section className="card plan-toolbar" aria-label="Plan scope">
      <label>Project<select value={project} onChange={event => scope({ project: event.target.value })}>
        {projects.value?.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select></label>
      <label>Plan<select value={plan} onChange={event => scope({
        project, ...(event.target.value ? { plan: event.target.value } : {}), ...(snapshot ? { snapshot } : {}),
      })}>
        <option value="">New plan</option>
        {plans.value?.map(item => <option key={item.id} value={item.id}>{item.objective}</option>)}
      </select></label>
      <label>Snapshot for new or revised plans<input value={snapshot}
        onChange={event => scope({ project, plan, revision, snapshot: event.target.value })} /></label>
    </section>
    {(projects.error || plans.error) && <p role="alert">{projects.error || plans.error}</p>}
    {!plan && project && snapshot && <NewPlan key={`${project}/${snapshot}`} project={project} snapshot={snapshot}
      save={async (intent, signal) => {
        const value = await createPlan(project, intent, signal)
        scope({ project, snapshot, plan: value.id })
        return value
      }} />}
    {!snapshot && !plan && <p className="note">Select a project with a published snapshot.</p>}
    {plan && <Workspace key={`${project}/${plan}/${revision}`} project={project} id={plan}
      snapshot={snapshot} revision={revision} change={next => scope({ project, snapshot, plan, revision: next })} />}
  </main>
}
