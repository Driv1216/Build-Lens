import { useEffect, useState, type FormEvent } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'
import { listProjects } from '../../api/projects'
import { advanceInvestigation, controlInvestigation, handoffInvestigation, replayInvestigationEvidence, inspectInvestigationReport, getInvestigation, investigationHistory, previewInvestigation, startInvestigation, type ExactPreview, type Investigation, type InvestigationIntent } from '../../api/investigations'
import { WorkflowPanel } from '../runtime/WorkflowPanel'
import { useRequest } from '../architecture/useRequest'

function Workspace({ project, id, onStatus }: { project: string; id: string; onStatus: (value: { id: string; status: string }) => void }) {
  const navigate = useNavigate()
  const [selected, setSelected] = useState<string[]>([])
  const [inspection, setInspection] = useState<Record<string, unknown> | null>(null)
  const [state, setState] = useState<Investigation | null>(null)
  const status = state?.status
  const [preview, setPreview] = useState<ExactPreview | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [automatic, setAutomatic] = useState(true)
  const [managed, setManaged] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    void getInvestigation(project, id, controller.signal).then(setState).catch(reason => {
      if (!controller.signal.aborted) setError(String(reason))
    })
    return () => controller.abort()
  }, [project, id])
  useEffect(() => { if (status) onStatus({ id, status }) }, [id, status, onStatus])
  useEffect(() => {
    if (!state || state.status !== 'running' || !automatic || busy || managed) return
    const controller = new AbortController()
    // One bounded request at a time. Closing/unmounting stops subsequent slices.
    const timer = window.setTimeout(() => {
      void advanceInvestigation(project, state, controller.signal).then(next => {
        if (!controller.signal.aborted) setState(next)
      }).catch(reason => {
        if (!controller.signal.aborted) { setAutomatic(false); setError(String(reason)) }
      })
    }, 150)
    return () => { window.clearTimeout(timer); controller.abort() }
  }, [project, state, automatic, busy, managed])
  useEffect(() => {
    if (!state || state.status !== 'awaiting_approval') { setPreview(null); return }
    const controller = new AbortController()
    void previewInvestigation(project, state, controller.signal).then(setPreview).catch(reason => {
      if (!controller.signal.aborted) setError(String(reason))
    })
    return () => controller.abort()
  }, [project, state])
  const reportInspection = useRequest(signal => state?.report
    ? inspectInvestigationReport(project, id, signal) : Promise.resolve(null), [project, id, state?.report?.integrity_digest])
  async function act(command: string) {
    if (!state) return
    setError(''); setBusy(true)
    try {
      const current = command === 'approve' ? state : await getInvestigation(project, id)
      const next = await controlInvestigation(project, current, command, undefined, command === 'approve' ? preview?.digest : undefined)
      setState(next); setAutomatic(true)
    } catch (reason) {
      setError(String(reason))
      // Cancellation may race an observation commit: refresh the committed version.
      try { setState(await getInvestigation(project, id)) } catch { /* Preserve the first error. */ }
    } finally { setBusy(false) }
  }
  if (!state) return <p role="status">Opening investigation…</p>
  const profile = state.effective_profile
  return <section aria-label="Investigation workspace" className="investigation-workspace">
    <header className="card"><p className="eyebrow">{state.status.replaceAll('_', ' ')} · checkpoint {state.checkpoint}</p>
      <h2>{state.intent.question}</h2>
      <p>{profile.name} · {state.usage.native_attempts ?? 0}/{profile.native_attempts} native attempts · {state.usage.model_attempts ?? 0}/{profile.model_attempts} model attempts · {Math.ceil((state.usage.active_ms ?? 0) / 1000)}/{profile.active_ms / 1000}s active work</p>
      <p>Snapshot <code>{state.intent.snapshot_id}</code>{state.intent.baseline_id && <> · baseline <code>{state.intent.baseline_id}</code></>}</p>
      <p>The reported symptom is a user observation. Native findings remain conditional; runtime verification is unavailable.</p>
      <div className="app-nav">
        {!managed && state.status === 'running' && <><button disabled={busy} onClick={() => void act('pause')}>Pause</button><button onClick={() => setAutomatic(value => !value)}>{automatic ? 'Stop automatic slices' : 'Continue automatically'}</button></>}
        {!managed && state.status === 'paused' && <button disabled={busy} onClick={() => void act('resume')}>Resume</button>}
        {!managed && !['completed', 'cancelled', 'stale'].includes(state.status) && <button disabled={busy} onClick={() => void act('cancel')}>Cancel</button>}
        <Link to={`/plan?project=${project}&snapshot=${state.intent.snapshot_id}`}>Open Plan workspace</Link> <Link to={`/explain?project=${project}&kind=investigation&run=${state.id}`}>Explain this investigation</Link>
      </div>
    </header>
    {!managed ? <button onClick={() => { setAutomatic(false); setManaged(true) }}>Use production workflow</button> :
      <WorkflowPanel project={project} nativeRun={id} revision={state.intent.snapshot_id}
        definition="investigation" confirmation={preview?.digest} onAdvance={() => {
          void getInvestigation(project, id).then(setState).catch(reason => setError(String(reason)))
        }} />}
    {error && <p role="alert" className="error">{error}</p>}
    {state.status === 'awaiting_approval' && <section className="card" aria-label="Exact model request">
      <h3>Approve this exact model request</h3><p>Previewing sends nothing. Each request needs its own approval.</p>
      {preview ? <><p>{preview.provider} · {preview.model} · {preview.destination}</p><p>Digest <code>{preview.digest}</code></p>
        <details><summary>Evidence, caveats, and canonical request</summary><pre>{preview.canonical}</pre></details>
        <button disabled={busy || managed} onClick={() => void act('approve')}>Approve and send once</button></> : <p role="status">Preparing exact preview…</p>}
      <button disabled={busy || managed} onClick={() => void act('skip')}>Skip and continue locally</button>
    </section>}
    <section className="card"><h3>Questions and coverage</h3><ul>{state.questions.map(question => <li key={question.id}><strong>{question.disposition}</strong> · {question.text}<p>{question.evidence.length} evidence references · {question.limits.join(', ')}</p></li>)}</ul></section>
    {(state.runtime_proposals?.length ?? 0) > 0 ? <section className="card"><h3>Proposed runtime follow-up</h3>
      <p>These model proposals require a fresh native episode approval. Review their evidence scope before use.</p>
      <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(state.runtime_proposals, null, 2)}</pre>
    </section> : null}
    <section className="card"><h3>Hypotheses and native findings</h3>{state.hypotheses.length === 0 && <p>No discriminating hypothesis has been established yet.</p>}
      {state.hypotheses.map(card => <article key={card.id} className="investigation-hypothesis">{state.report && <label><input type="checkbox" checked={selected.includes(card.id)} onChange={event => setSelected(items => event.target.checked ? [...items, card.id] : items.filter(item => item !== card.id))} /> Select for Plan handoff</label>}<h4>{card.prediction}</h4>
        {card.mechanical.map((assessment, index) => <div key={index}><strong>Native proposition: {assessment.outcome}</strong><p>{assessment.proposition.subject} · {assessment.proposition.property}</p><p>{assessment.proposition.condition.join('; ')}</p><small>{assessment.rule} · {assessment.limits.join('; ')}</small></div>)}
        <p><strong>Interpretation · {card.interpretation.attributed_to} · {card.interpretation.status}</strong></p><p>{card.interpretation.text}</p>
        <p>Possible refuter or gap: {card.refuter_or_gap}</p><p>Counterevidence: {card.interpretation.counterevidence.join(', ') || 'None admitted; this does not establish absence.'}</p><p>Unresolved alternatives: {card.interpretation.alternatives.join('; ')}</p>
      </article>)}
    </section>
    <section className="card"><h3>Retained evidence</h3>{state.evidence.map(item => <details key={item.id}><summary>{item.handle.kind} · {item.handle.locator ?? item.handle.key} · {item.handle.replay}</summary><p>Reference <code>{item.id}</code> · receipt <code>{item.receipt}</code></p><p>{item.limits.join('; ')}</p><pre>{JSON.stringify(item.captured, null, 2)}</pre><button onClick={() => { void replayInvestigationEvidence(project, id, item.id).then(setInspection).catch(reason => setError(String(reason))) }}>Replay evidence</button></details>)}</section>
    {inspection && <section className="card" aria-label="Evidence replay result"><h3>Evidence inspection</h3><pre>{JSON.stringify(inspection, null, 2)}</pre></section>}
    <section className="card"><h3>Coverage limits</h3><ul>{state.limits.map(limit => <li key={limit}>{limit}</li>)}</ul></section>
    {state.report && <section className="card"><h3>Retained terminal report</h3><p>{state.report.stop_reason}</p><p>Digest <code>{state.report.integrity_digest}</code></p><p>{state.report.next_check}</p><ul>{state.report.surviving_alternatives.map(item => <li key={item}>{item}</li>)}</ul><p>Evidence replay and freshness are assessed separately from report integrity.</p>
      {reportInspection.value && <dl><dt>Report integrity</dt><dd>{reportInspection.value.integrity}</dd><dt>Evidence availability</dt><dd>{reportInspection.value.evidence_availability}</dd><dt>Evidence verification</dt><dd>{reportInspection.value.evidence_verification}</dd><dt>Authority freshness</dt><dd>{reportInspection.value.freshness}</dd><dt>Contract compatibility</dt><dd>{reportInspection.value.contract_compatibility}</dd></dl>}
      {reportInspection.error && <p role="status">Report inspection unavailable: {reportInspection.error}</p>}<button disabled={busy || selected.length === 0} onClick={() => { setBusy(true); void handoffInvestigation(project, state, selected).then(plan => navigate(`/plan?project=${project}&plan=${plan.id}`)).catch(reason => setError(String(reason))).finally(() => setBusy(false)) }}>Hand selected findings to Plan</button></section>}
  </section>
}

function ProjectWorkspace({ project }: { project: string }) {
  const [params, setParams] = useSearchParams()
  const id = params.get('run') ?? ''
  const [currentStatus, setCurrentStatus] = useState<{ id: string; status: string } | null>(null)
  const [question, setQuestion] = useState('')
  const [snapshot, setSnapshot] = useState(params.get('snapshot') ?? '')
  const [baseline, setBaseline] = useState('')
  const [paths, setPaths] = useState(params.get('locator') ?? '')
  const [identifiers, setIdentifiers] = useState('')
  const [profile, setProfile] = useState<InvestigationIntent['profile']>('local')
  const [model, setModel] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const history = useRequest(signal => investigationHistory(project, signal), [project, id])
  async function start(event: FormEvent) {
    event.preventDefault(); setBusy(true); setError('')
    try {
      const lines = (value: string) => value.split('\n').map(item => item.trim()).filter(Boolean)
      const state = await startInvestigation(project, { question, snapshot_id: snapshot.trim(), baseline_id: baseline.trim() || null, locators: lines(paths), identifiers: lines(identifiers), profile, model_opt_in: profile !== 'local' && model })
      setParams({ project, snapshot, run: state.id })
    } catch (reason) { setError(String(reason)) } finally { setBusy(false) }
  }
  return <>
    <form className="card" onSubmit={start}><h2>Start an investigation</h2>
      <label>Question or reported symptom<textarea value={question} onChange={event => setQuestion(event.target.value)} required minLength={3} maxLength={4096} /></label>
      <label>Primary snapshot ID<input required value={snapshot} onChange={event => setSnapshot(event.target.value)} /></label>
      <label>Optional baseline snapshot ID<input value={baseline} onChange={event => setBaseline(event.target.value)} /></label>
      <label>Optional paths, one per line<textarea value={paths} onChange={event => setPaths(event.target.value)} /></label>
      <label>Optional identifiers, one per line<textarea value={identifiers} onChange={event => setIdentifiers(event.target.value)} /></label>
      <label>Work profile<select value={profile} onChange={event => setProfile(event.target.value as InvestigationIntent['profile'])}><option value="local">Local · 12 native / 0 model · 75 seconds</option><option value="standard">Standard · 18 native / 3 model · 120 seconds</option><option value="deeper">Deeper · 36 native / 5 model · 240 seconds</option></select></label>
      {profile !== 'local' && <label><input type="checkbox" checked={model} onChange={event => setModel(event.target.checked)} /> Allow exact model request previews; approve each send separately</label>}
      <button disabled={busy}>{busy ? 'Starting…' : 'Start and advance automatically'}</button>{error && <p role="alert">{error}</p>}
    </form>
    <nav className="card" aria-label="Investigation history"><h2>Retained investigations</h2>{history.value?.map(item => <p key={item.id}><Link to={`/investigate?project=${project}&run=${item.id}`}>{item.question}</Link> · {currentStatus?.id === item.id ? currentStatus.status : item.status}</p>)}</nav>
    {id && <Workspace key={`${project}:${id}`} project={project} id={id} onStatus={setCurrentStatus} />}
  </>
}

export function InvestigatePage() {
  const [params, setParams] = useSearchParams()
  const projects = useRequest(signal => listProjects(signal), [])
  const project = params.get('project') ?? ''
  return <main className="shell"><header><p className="eyebrow">Read-only Investigator</p><h1>Investigate with evidence</h1><nav className="app-nav"><Link to="/">Projects</Link><Link to="/explore">Explore</Link><Link to="/flows">Flows</Link><Link to="/impact">Impact</Link><Link to="/plan">Plan</Link></nav><p>Follow questions, conditional witnesses, counterevidence and meaningful coverage boundaries.</p></header>
    <label>Project<select value={project} onChange={event => setParams({ project: event.target.value })}><option value="">Select a project</option>{projects.value?.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
    {project && <ProjectWorkspace key={project} project={project} />}
  </main>
}
