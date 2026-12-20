import { useEffect, useState } from 'react'
import { activateSession, currentSession, type OperatorSession } from '../../api/build'
import { runtimeRequest, type Workflow } from '../../api/runtime'

type Props = {
  project: string; nativeRun: string; revision: string
  definition: Workflow['spec']['definition']; verification?: string
  operator?: OperatorSession; confirmation?: string; onAdvance?: () => void; onManaged?: () => void
}

export function WorkflowPanel({ project, nativeRun, revision, definition, verification,
  operator, confirmation, onAdvance, onManaged }: Props) {
  const [session, setSession] = useState(operator ?? null)
  const [code, setCode] = useState('')
  const [history, setHistory] = useState<Workflow[]>([])
  const [workflow, setWorkflow] = useState<Workflow | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [events, setEvents] = useState<unknown[]>([])
  const [repair, setRepair] = useState(false)
  const [exploration, setExploration] = useState('')
  const [review, setReview] = useState('')
  const [preview, setPreview] = useState<{
    kind: string; body: unknown; confirmation: string; review_required: boolean; review: string
  } | null>(null)
  useEffect(() => {
    const controller = new AbortController()
    setPreview(null)
    if (workflow?.pending_ref) {
      void runtimeRequest<NonNullable<typeof preview>>(project, `/${workflow.id}/preview`,
        undefined, undefined, controller.signal).then(value => {
          if (!controller.signal.aborted) { setPreview(value); setReview(value.review ?? '') }
        }).catch(reason => { if (!controller.signal.aborted) setError(String(reason)) })
    }
    return () => controller.abort()
  }, [project, workflow?.id, workflow?.generation, workflow?.pending_ref])
  useEffect(() => {
    if (operator) return
    const controller = new AbortController()
    void currentSession(controller.signal).then(value => {
      if (!controller.signal.aborted) setSession(value)
    }).catch(() => { /* Pairing is offered below. */ })
    return () => controller.abort()
  }, [operator])
  useEffect(() => {
    if (session?.project !== project) return
    const controller = new AbortController()
    void runtimeRequest<Workflow[]>(project, '', undefined, undefined, controller.signal)
      .then(value => { if (!controller.signal.aborted) setHistory(value.filter(item =>
        item.spec.native_run === nativeRun && item.spec.verification === (verification ?? null))) })
      .catch(reason => { if (!controller.signal.aborted) setError(String(reason)) })
    return () => controller.abort()
  }, [project, nativeRun, session?.project, verification])
  async function perform(action: () => Promise<void>) {
    setBusy(true); setError('')
    try { await action() } catch (reason) { setError(String(reason)) } finally { setBusy(false) }
  }
  async function refresh(id: string) {
    const [state, retained] = await Promise.all([
      runtimeRequest<Workflow>(project, `/${id}`),
      runtimeRequest<unknown[]>(project, `/${id}/events?after=0`),
    ])
    setWorkflow(state); setEvents(retained); onAdvance?.(); onManaged?.()
  }
  async function action(command: 'advance' | 'recover' | 'cancel' | 'resume') {
    if (!workflow || !session) return
    const details: Record<string, unknown> = { generation: workflow.generation, request: crypto.randomUUID() }
    if (command === 'resume') {
      const approved = preview?.confirmation ?? confirmation
      if (!approved || (preview?.review_required && preview.review !== review)) return
      const decision = await runtimeRequest<{ id: string }>(project, `/${workflow.id}/decisions`,
        session.csrf, { ...details, confirmation: approved, review: preview?.review ?? '' })
      details.request = crypto.randomUUID(); details.decision = decision.id
    }
    await runtimeRequest(project, `/${workflow.id}/${command}`, session.csrf, details)
    await refresh(workflow.id)
  }
  return <section className="card" aria-label="Production workflow">
    <h3>Production workflow</h3>
    <p>Each advance runs a bounded native operation. Reopening reads retained progress.</p>
    {error ? <p role="alert">{error}</p> : null}
    {session?.project !== project ? <form onSubmit={event => {
      event.preventDefault(); void perform(async () => { setSession(await activateSession(code)); setCode('') })
    }}>
      <p>Issue a project pairing code with <code>buildlens build pair PROJECT</code>.</p>
      <label>Operator pairing code<input type="password" required autoComplete="one-time-code"
        value={code} onChange={event => setCode(event.target.value)} /></label>
      <button disabled={busy}>Pair workflow controls</button>
    </form> : <>
      {history.map(item => <button key={item.id} disabled={busy}
        onClick={() => void perform(() => refresh(item.id))}>Open workflow {item.id} · {item.status}</button>)}
      {!workflow && definition === 'verification_repair' ? <label><input type="checkbox"
        checked={repair} disabled={busy} onChange={event => setRepair(event.target.checked)} />
        Allow separately approved repair rounds within this Build grant</label> : null}
      {!workflow && definition === 'investigation' ? <label>Runtime episode binding (optional JSON)
        <textarea rows={5} maxLength={65536} value={exploration} disabled={busy}
          onChange={event => setExploration(event.target.value)} />
        <small>Bind a Build run, sealed checkpoint, environment and exact exploration job. Execution requires a separate native approval.</small>
      </label> : null}
      {!workflow ? <button disabled={busy} onClick={() => void perform(async () => {
        const value = await runtimeRequest<Workflow>(project, '', session.csrf, {
          generation: 0, request: crypto.randomUUID(), spec: {
            definition, native_run: nativeRun, revision, verification: verification ?? null,
            ...(exploration.trim() ? { exploration: JSON.parse(exploration) } : {}),
            ...(repair ? { repair: { max_rounds: 2, paths: [], diagnostic_jobs: [] } } : {}),
          },
        })
        setWorkflow(value); setHistory([value]); onAdvance?.(); onManaged?.()
      })}>Create production workflow</button> : null}
      {workflow ? <>
        <p role="status">{workflow.status} · {workflow.phase} · generation {workflow.generation}</p>
        <code>{workflow.id}</code>
        <button disabled={busy || workflow.status === 'running'} onClick={() => { setWorkflow(null); setPreview(null); setExploration('') }}>New workflow</button>
        {['ready', 'paused'].includes(workflow.status) && !workflow.pending_ref ? <button disabled={busy}
          onClick={() => void perform(() => action('advance'))}>Advance workflow</button> : null}
        {workflow.pending_ref ? <><p>Pending native decision <code>{workflow.pending_ref}</code></p>
          {preview ? <details><summary>Review exact native decision · {preview.kind}</summary>
            <pre>{JSON.stringify(preview.body, null, 2)}</pre></details> : null}
          {preview?.review_required ? <>
            <label>Material impact review for these exact changed paths<textarea value={review}
              minLength={20} maxLength={4000} onChange={event => setReview(event.target.value)} /></label>
            <button disabled={busy || review.trim().length < 20} onClick={() => void perform(async () => {
              setPreview(await runtimeRequest(project, `/${workflow.id}/preview`, session?.csrf, {
                generation: workflow.generation, request: crypto.randomUUID(), review,
              }))
            })}>Review repaired comparison</button>
          </> : null}
          <button disabled={busy || !(preview?.confirmation ?? confirmation) ||
            (workflow.version === 'runtime.v2' && !preview) ||
            Boolean(preview?.review_required && (preview.review !== review || review.trim().length < 20))}
            onClick={() => void perform(() => action('resume'))}>
            Approve displayed native decision and resume</button></> : null}
        {['running', 'recovery_required'].includes(workflow.status) ? <button disabled={busy}
          onClick={() => void perform(() => action('recover'))}>Reconcile and recover</button> : null}
        {!['complete', 'cancelled'].includes(workflow.status) ? <button disabled={busy}
          onClick={() => void perform(() => action('cancel'))}>Cancel workflow</button> : null}
        <button disabled={busy} onClick={() => void perform(() => refresh(workflow.id))}>Refresh retained progress</button>
        <details><summary>Retained workflow events</summary><pre>{JSON.stringify(events, null, 2)}</pre></details>
      </> : null}
    </>}
  </section>
}
