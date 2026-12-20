import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { Link, useSearchParams } from 'react-router'
import { ApiError } from '../../api/client'
import { BuildCompletion } from './BuildCompletion'
import {
  activateSession, currentSession, getObligations, getRun, revokeSession, transition,
  type OperatorSession, type RunView, type ObligationView,
} from '../../api/build'

function message(error: unknown): string {
  return error instanceof Error ? error.message : 'Build request failed'
}

function expired(error: unknown): boolean {
  return error instanceof ApiError && (error.status === 401 ||
    ['BUILD_OPERATOR_SESSION_REQUIRED', 'BUILD_CSRF_REQUIRED'].includes(error.code))
}

const tiers = ['Claim', 'Execution observation', 'Controlled check', 'Independent probe']

export function BuildPage() {
  const [session, setSession] = useState<OperatorSession | null>(null)
  const [checking, setChecking] = useState(true)
  const [unavailable, setUnavailable] = useState(false)
  const [code, setCode] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [params, setParams] = useSearchParams()
  const run = params.get('run') ?? ''
  const [inputRun, setInputRun] = useState(run)
  const sessionExpired = useCallback(() => setSession(null), [])

  useEffect(() => {
    const controller = new AbortController()
    currentSession(controller.signal).then(setSession).catch((reason: unknown) => {
      if (!controller.signal.aborted && !(reason instanceof ApiError && reason.status === 401)) {
        if (reason instanceof ApiError && reason.code === 'BUILD_DISABLED') setUnavailable(true)
        setError(message(reason))
      }
    }).finally(() => { if (!controller.signal.aborted) setChecking(false) })
    return () => controller.abort()
  }, [])

  async function pair(event: FormEvent) {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      setSession(await activateSession(code.trim()))
      setCode('')
    } catch (reason) { setError(message(reason)) } finally { setBusy(false) }
  }

  async function unpair() {
    if (!session) return
    setBusy(true)
    setError('')
    try {
      await revokeSession(session.csrf)
      setSession(null)
    } catch (reason) { setError(message(reason)) } finally { setBusy(false) }
  }

  return <main className="shell">
    <header><nav className="app-nav"><Link to="/">Projects</Link> <Link to="/plan">Engineering plans</Link></nav>
      <h1>Build</h1>
    </header>
    {error ? <p role="alert" className="error">{error}</p> : null}
    {checking ? <p role="status">Checking operator session…</p> : null}
    {!checking && !session && !unavailable ? <section className="card">
      <h2>Pair this browser</h2>
      <p>Issue a project pairing code with <code>buildlens build pair PROJECT</code> in your local terminal.</p>
      <form onSubmit={pair}>
        <label>Single-use pairing code<input type="password" value={code} required maxLength={128}
          autoComplete="one-time-code" onChange={event => setCode(event.target.value)} /></label>
        <button disabled={busy}>{busy ? 'Pairing…' : 'Pair browser'}</button>
      </form>
    </section> : null}
    {session ? <>
      <section className="card">
        <div className="section-heading"><h2>Project <code>{session.project}</code></h2>
          <button type="button" disabled={busy} onClick={() => void unpair()}>Disconnect browser</button></div>
        <form onSubmit={event => { event.preventDefault(); setParams({ run: inputRun.trim() }) }}>
          <label>Build run<input value={inputRun} required maxLength={36}
            onChange={event => setInputRun(event.target.value)} /></label>
          <button type="submit">Open run</button>
        </form>
      </section>
      {run ? <RunPanel key={session.project + run} session={session} run={run}
        onSessionExpired={sessionExpired} /> : null}
    </> : null}
  </main>
}

function RunPanel({ session, run, onSessionExpired }: {
  session: OperatorSession; run: string; onSessionExpired: () => void
}) {
  const [view, setView] = useState<RunView | null>(null)
  const [obligations, setObligations] = useState<ObligationView | null>(null)
  const [error, setError] = useState('')
  const [obligationError, setObligationError] = useState('')
  const [refresh, setRefresh] = useState(0)
  const [busy, setBusy] = useState(false)
  const [selectedCheckpoint, setSelectedCheckpoint] = useState('')

  useEffect(() => {
    const controller = new AbortController()
    getRun(session.project, run, controller.signal).then(value => {
      if (!controller.signal.aborted) { setView(value); setError('') }
    }).catch(reason => {
      if (!controller.signal.aborted) {
        setView(null); setObligations(null); setError(message(reason))
        if (expired(reason)) onSessionExpired()
      }
    })
    getObligations(session.project, run, controller.signal).then(value => {
      if (!controller.signal.aborted) { setObligations(value); setObligationError('') }
    }).catch(reason => { if (!controller.signal.aborted) setObligationError(message(reason)) })
    return () => controller.abort()
  }, [session.project, run, refresh, onSessionExpired])

  async function act(action: string, details: Record<string, unknown> = {}) {
    if (!view) return
    setBusy(true)
    setError('')
    try {
      await transition(session.project, run, action, view.state.generation, session.csrf, details)
      setView(null)
      setObligations(null)
      setSelectedCheckpoint('')
      setRefresh(value => value + 1)
    } catch (reason) {
      setError(message(reason))
      if (expired(reason)) onSessionExpired()
    } finally { setBusy(false) }
  }

  const state = view?.state
  const applicable = state && obligations?.checkpoint === state.checkpoint &&
    obligations.generation === state.generation ? obligations.obligations : null

  return <>
    {error ? <p role="alert" className="error">{error}</p> : null}
    <button type="button" disabled={busy} onClick={() => setRefresh(value => value + 1)}>Refresh run</button>
    {!state && !error ? <p role="status">Loading candidate…</p> : null}
    {state ? <>
      <section className="card">
        <h2>{state.status.replaceAll('_', ' ')}</h2>
        <p>Run <code>{run}</code></p>
        <p>Candidate <code>{state.checkpoint}</code></p>
        <Link to={`/explain?project=${state.grant.project}&kind=build&run=${state.grant.run}`}>Explain this Build</Link>
        <p>Strategy {state.grant.strategy} · {state.grant.approval ? 'Approval generation ' + state.grant.approval_generation : 'Legacy approval'} · Independent verification required</p>
        <p>Approved revision <code>{state.grant.revision_digest}</code></p>
        <p>Baseline <code>{state.grant.baseline}</code></p>
        <h3>Write authority</h3>
        <p>{state.grant.scope.effects.join(', ')}</p>
        <ul>{[...state.grant.scope.paths, ...state.grant.scope.directories.map(path => path + '/')].map(
          path => <li key={path}><code>{path}</code></li>,
        )}</ul>
        {state.grant.scope.protected.length ? <>
          <h3>Protected paths</h3>
          <ul>{state.grant.scope.protected.map(path => <li key={path}><code>{path}</code></li>)}</ul>
        </> : null}
        <details><summary>Execution allowance</summary>
          <p>{state.grant.budget.profile} profile</p>
          <p>{state.grant.budget.vm.vcpus} CPUs · {state.grant.budget.vm.memory_mib} MiB RAM · {state.grant.budget.vm.writable_disk_mib} MiB disk</p>
          <table><thead><tr><th>Resource</th><th>Used</th><th>Limit</th></tr></thead>
            <tbody>{Object.entries(state.grant.budget.work).filter(([name]) =>
              name !== 'repair_attempts_per_failure',
            ).map(([name, limit]) => <tr key={name}>
              <td>{name.replaceAll('_', ' ')}</td><td>{state.used[name] ?? 0}</td><td>{limit}</td>
            </tr>)}</tbody>
          </table>
          <p>Repair attempts per failure {state.grant.budget.work.repair_attempts_per_failure}</p>
        </details>
        {state.status === 'approval_required' ? <button disabled={busy || !view?.grantDigest}
          onClick={() => void act('approve', { confirmation: view?.grantDigest ?? '' })}>
          Approve displayed write grant</button> : null}
        {state.status !== 'cancelled' ? <button disabled={busy}
          onClick={() => void act('cancel')}>Cancel run</button> : null}
        {state.status === 'editing' ? <button disabled={busy || !view?.digest}
          onClick={() => void act('recover-edit', { confirmation: view?.digest ?? '' })}>
          Recover interrupted edit</button> : null}
      </section>
      <BuildCompletion state={state} session={session} />
      <section className="card"><h2>Coding decisions</h2>
        <p>{state.agent ? state.agent.phase.replaceAll('_', ' ') : 'Not started'}</p>
        {state.agent?.stop_reason ? <p role="status">{state.agent.stop_reason.replaceAll('_', ' ')}</p> : null}
        {state.status === 'ready' && (!state.agent || state.agent.phase === 'idle') ?
          <button disabled={busy} onClick={() => void act('agent/preview', { paths: [] })}>
            Prepare next model request</button> : null}
        {state.status === 'ready' && state.agent?.phase === 'paused' &&
          ['blocked', 'no_progress', 'repeated_failure', 'interrupted_round'].includes(state.agent.stop_reason ?? '') ?
          <button disabled={busy || !view?.digest}
            onClick={() => void act('agent/resume', { confirmation: view?.digest ?? '' })}>
            Resume with existing allowances</button> : null}
        {state.agent?.pending ? <>
          <p>{state.agent.pending.provider} · {state.agent.pending.model}</p>
          <p>Reserved token allowance {state.agent.pending.token_reservation}</p>
          <p>Expires {new Date(state.agent.pending.expires * 1000).toLocaleString()}</p>
          <p>Request <code>{state.agent.pending.request_digest}</code></p>
          <details><summary>Review exact outbound content</summary>
            <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify({
              body: state.agent.pending.body, settings: state.agent.pending.settings,
            }, null, 2)}</pre>
          </details>
          <button disabled={busy || state.agent.phase !== 'awaiting_outbound'}
            onClick={() => void act('agent/generate', { confirmation: state.agent?.pending?.request_digest })}>
            Approve and send this request</button>
        </> : null}
        {state.agent?.decision ? <>
          <p>{state.agent.decision.rationale}</p>
          <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(state.agent.decision.action, null, 2)}</pre>
          <button disabled={busy || state.agent.phase !== 'action_ready'}
            onClick={() => void act('agent/advance')}>Perform checked proposal</button>
        </> : null}
        {state.agent && ['preparing', 'model_running', 'action_running'].includes(state.agent.phase) ?
          <button disabled={busy || !view?.digest}
            onClick={() => void act('agent/recover', { confirmation: view?.digest ?? '' })}>
            Recover interrupted coding round</button> : null}
        {state.agent?.observations.length ? <details><summary>Native observations</summary>
          {state.agent.observations.slice(-6).map((observation, index) => <div key={index}>
            <h3>{observation.kind.replaceAll('_', ' ')}</h3>
            <p>Candidate <code>{observation.checkpoint}</code></p>
            <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(observation.payload, null, 2)}</pre>
          </div>)}
        </details> : null}
      </section>
      <section className="card"><h2>Implementation tasks</h2>
        <ul>{state.tasks.map(task => <li key={task.id}>
          <strong>{task.id}</strong> — {task.status}
          {task.prerequisites.length ? <p>Requires {task.prerequisites.join(', ')}</p> : null}
          {task.status === 'implementing' && state.status === 'ready' ? <button disabled={busy}
            onClick={() => void act('complete-task', { task: task.id })}>Mark implementation complete</button> : null}
        </li>)}</ul>
        {['ready', 'ready_for_verification'].includes(state.status) && state.checkpoints.length > 1 ?
          <form onSubmit={event => { event.preventDefault(); void act('rollback', { checkpoint: selectedCheckpoint }) }}>
            <label>Restore checkpoint<select required value={selectedCheckpoint}
              onChange={event => setSelectedCheckpoint(event.target.value)}>
              <option value="">Select a checkpoint</option>
              {state.checkpoints.filter(checkpoint => checkpoint !== state.checkpoint).map(checkpoint =>
                <option key={checkpoint} value={checkpoint}>{checkpoint}</option>)}
            </select></label><p>Restoring a checkpoint reopens implementation tasks.</p>
            <button disabled={busy || !selectedCheckpoint}>Restore checkpoint</button>
          </form> : null}
      </section>
      <section className="card"><h2>Verification obligations</h2>
        {obligationError ? <p role="alert">{obligationError}</p> : null}
        {applicable ? <ul>{applicable.map(obligation => <li key={obligation.id}>
          <h3>{obligation.property}</h3>
          <p>{obligation.target}</p><p>{obligation.setup}</p><p>{obligation.expected}</p>
          <p>{obligation.mandatory ? 'Required' : 'Supplemental'} · {tiers[obligation.required_tier]} · {obligation.outcome}</p>
        </li>)}</ul> : <p>Current candidate obligations are unavailable.</p>}
      </section>
    </> : null}
  </>
}
