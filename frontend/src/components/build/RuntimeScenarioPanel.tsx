import { useState } from 'react'
import { buildRequest, type BuildRun, type OperatorSession } from '../../api/build'

type Frozen = {
  job: Record<string, unknown>; scenario_digest: string; source_attempt: string
  source_revision: string; oracle: null; oracle_review_required: true; coverage: string
}

export function RuntimeScenarioPanel({ state, session }: { state: BuildRun; session: OperatorSession }) {
  const [input, setInput] = useState('')
  const [reviewed, setReviewed] = useState(false)
  const [execution, setExecution] = useState('')
  const [frozen, setFrozen] = useState<Frozen | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [bindings, setBindings] = useState('[]')
  const [localization, setLocalization] = useState<unknown>(null)
  const [variantInput, setVariantInput] = useState('{"optional":[]}')
  const [variantPreview, setVariantPreview] = useState<{ body: { generation: number }; confirmation: string } | null>(null)
  const [variantResult, setVariantResult] = useState<unknown>(null)
  const project = session.project, run = state.grant.run
  async function inspect(id: string) {
    const value = await buildRequest<Frozen>(project, run,
      `diagnostics/${encodeURIComponent(id)}/scenario`, session.csrf)
    setFrozen(value); setVariantPreview(null); setVariantResult(null)
  }
  async function perform(action: () => Promise<void>) {
    setBusy(true); setError('')
    try { await action() } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Runtime scenario failed')
    } finally { setBusy(false) }
  }
  return <details>
    <summary>Runtime reproduction and scenario freezing</summary>
    <p>Review the fixture, actions and allowed traffic. Each run starts fresh disposable services.
      Expected values are approved separately in Verify.</p>
    {error ? <p role="alert" className="error">{error}</p> : null}
    <label>Browser scenario job (JSON)<textarea rows={7} maxLength={65536} value={input} disabled={busy}
      onChange={event => { setInput(event.target.value); setReviewed(false); setFrozen(null); setLocalization(null) }} /></label>
    <label><input type="checkbox" checked={reviewed} disabled={busy} onChange={event => setReviewed(event.target.checked)} />
      I reviewed these actions, traffic, fixture and disposable state.</label>
    <button disabled={busy || !reviewed || !input || !['ready', 'ready_for_verification'].includes(state.status)}
      onClick={() => void perform(async () => {
        const job: unknown = JSON.parse(input)
        if (!job || typeof job !== 'object' || !('recipe' in job) || job.recipe !== 'browser_scenario') {
          throw new Error('Use a registered browser scenario job.')
        }
        const current = await buildRequest<BuildRun>(project, run, '', session.csrf)
        const id = crypto.randomUUID(); setExecution(id); setFrozen(null); setLocalization(null)
        await buildRequest(project, run, 'diagnostics', session.csrf,
          { generation: current.generation, request: id, job })
        await inspect(id); setReviewed(false)
      })}>Run reviewed scenario</button>
    <label>Runtime attempt<input maxLength={36} value={execution} disabled={busy}
      onChange={event => { setExecution(event.target.value); setFrozen(null); setLocalization(null); setVariantPreview(null); setVariantResult(null) }} /></label>
    <button disabled={busy || !execution} onClick={() => void perform(() => inspect(execution))}>
      Review recorded scenario</button>
    {frozen ? <>
      <p>Recorded actions are frozen for revision <code>{frozen.source_revision}</code>.
        Define the expected observations in Verify before approving a comparison.</p>
      <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(frozen, null, 2)}</pre>
    </> : null}
    {execution ? <p><a href={`/api/v1/projects/${encodeURIComponent(project)}/builds/${encodeURIComponent(run)}/diagnostics/${encodeURIComponent(execution)}/capture`}
      target="_blank" rel="noreferrer">Open masked capture (when enabled for this attempt)</a></p> : null}
    <label>Runtime property bindings (JSON)<textarea rows={3} maxLength={8192} value={bindings} disabled={busy}
      onChange={event => { setBindings(event.target.value); setLocalization(null); setVariantPreview(null) }} /></label>
    <button disabled={busy || !execution} onClick={() => void perform(async () => {
      setLocalization(await buildRequest(project, run,
        `diagnostics/${encodeURIComponent(execution)}/localization`, session.csrf,
        { bindings: JSON.parse(bindings) }))
    })}>Inspect runtime divergence and source witnesses</button>
    <label>Intervention or optional step removals (JSON)<textarea rows={3} maxLength={4096} value={variantInput} disabled={busy}
      onChange={event => { setVariantInput(event.target.value); setVariantPreview(null); setVariantResult(null) }} /></label>
    <button disabled={busy || !execution} onClick={() => void perform(async () => {
      const current = await buildRequest<BuildRun>(project, run, '', session.csrf)
      setVariantPreview(await buildRequest(project, run, `diagnostics/${encodeURIComponent(execution)}/variants/preview`, session.csrf,
        { ...JSON.parse(variantInput), bindings: JSON.parse(bindings), generation: current.generation, request: crypto.randomUUID() }))
    })}>Preview fresh diagnostic variants</button>
    {variantPreview ? <>
      <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(variantPreview, null, 2)}</pre>
      <button disabled={busy} onClick={() => void perform(async () => {
        setVariantResult(await buildRequest(project, run, `diagnostics/${encodeURIComponent(execution)}/variants`, session.csrf,
          { ...JSON.parse(variantInput), bindings: JSON.parse(bindings), generation: variantPreview.body.generation,
            request: crypto.randomUUID(), confirmation: variantPreview.confirmation }))
        setVariantPreview(null)
      })}>Approve and run these variants</button>
    </> : null}
    {variantResult ? <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(variantResult, null, 2)}</pre> : null}
    {localization ? <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>
      {JSON.stringify(localization, null, 2)}</pre> : null}
  </details>
}
