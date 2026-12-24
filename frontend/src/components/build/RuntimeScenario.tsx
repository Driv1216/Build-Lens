import { useState } from 'react'
import { getBuildPart, postBuildPart, type OperatorSession, type RunView } from '../../api/build'
import { API_ROOT, segment } from '../../api/http'
import { useDraft } from '../../session/context'
import { Button, Panel, TextArea, TextField } from '../../ui'
import { useWrite } from '../operator/paired'
import { Raw, WriteError } from '../operator/parts'
import { runKey } from './useRun'

type Frozen = { job: Record<string, unknown>; scenario_digest: string; source_attempt: string; source_revision: string; coverage: string }
type Variants = { body: { generation: number } & Record<string, unknown>; confirmation: string }

function parsed(text: string): unknown {
  try { return JSON.parse(text) } catch { throw new Error('This is not valid JSON. Nothing was sent.') }
}

/** Reproduce behaviour in a browser scenario. A recording never supplies its own expected values. */
export function RuntimeScenario({ session, view }: { session: OperatorSession; view: RunView }) {
  const { state } = view
  const { run } = state.grant
  const [job, setJob] = useDraft(`scenario-job/${run}`)
  const [bindings, setBindings] = useDraft(`scenario-bindings/${run}`, '[]')
  const [changes, setChanges] = useDraft(`scenario-variants/${run}`, '{"optional":[]}')
  const [attempt, setAttempt] = useDraft(`scenario-attempt/${run}`)
  const [reviewed, setReviewed] = useState(false)
  const path = `diagnostics/${segment(attempt)}`
  const refresh = { changed: [runKey(session.project, run)] }

  const inspect = useWrite((id: string) => getBuildPart<Frozen>(session.project, run, `diagnostics/${segment(id)}/scenario`), { changed: [] })
  const start = useWrite(async () => {
    const value = parsed(job)
    if (typeof value !== 'object' || value === null || !('recipe' in value) || value.recipe !== 'browser_scenario') throw new Error('The job must use the recipe "browser_scenario". Nothing was sent.')
    const request = crypto.randomUUID()
    setAttempt(request)
    await postBuildPart(session, run, 'diagnostics', { generation: state.generation, request, job: value })
    return request
  }, { ...refresh, onSuccess: id => { setReviewed(false); inspect.mutate(id) } })
  const localize = useWrite(async () => postBuildPart(session, run, `${path}/localization`, { bindings: parsed(bindings) }), { changed: [] })
  const variants = (body: Record<string, unknown>) => ({ ...parsed(changes) as object, bindings: parsed(bindings), request: crypto.randomUUID(), ...body })
  const preview = useWrite(async () => postBuildPart<Variants>(session, run, `${path}/variants/preview`, variants({ generation: state.generation })), { changed: [] })
  const execute = useWrite(async (value: Variants) => postBuildPart(session, run, `${path}/variants`, variants({ generation: value.body.generation, confirmation: value.confirmation })), { ...refresh, onSuccess: () => preview.reset() })
  const forget = () => { inspect.reset(); localize.reset(); preview.reset(); execute.reset() }
  const runnable = ['ready', 'ready_for_verification'].includes(state.status)

  return <Panel title="Browser scenarios"><details><summary>Record or inspect a scenario</summary><div className="form">
    <p className="muted">Runs a described browser session against the candidate in the sandbox. It records what happened. Say what should happen when you prepare verification.</p>
    <TextArea label="Scenario job (JSON)" evidence rows={6} maxLength={65536} value={job} onChange={event => { setJob(event.target.value); setReviewed(false) }} />
    <label className="check"><input type="checkbox" checked={reviewed} onChange={event => setReviewed(event.target.checked)} />I reviewed its actions, its allowed network traffic and its test data.</label>
    <Button disabled={!reviewed || !job.trim() || !runnable} busy={start.isPending} onClick={() => start.mutate(undefined)}>Run the scenario</Button>
    <WriteError error={start.error} title="The scenario did not run." />
    <TextField label="Recorded attempt" evidence maxLength={36} value={attempt} hint="Filled in when you run one. The Build record lists earlier attempts as diagnostics." onChange={event => { setAttempt(event.target.value.trim()); forget() }} />
    <div className="step-actions"><Button disabled={!attempt} busy={inspect.isPending} onClick={() => inspect.mutate(attempt)}>Open the recording</Button>
      {attempt ? <a href={`${API_ROOT}/projects/${segment(session.project)}/builds/${segment(run)}/${path}/capture`} target="_blank" rel="noreferrer">Open its masked screenshot</a> : null}</div>
    <WriteError error={inspect.error} title="The recording could not be opened." />
    {inspect.data ? <><p>These actions are frozen for revision <code>{inspect.data.source_revision.slice(0, 12)}</code>. {inspect.data.coverage}</p><Raw label="Frozen recording" value={inspect.data} /></> : null}
    <TextArea label="Property bindings (JSON)" evidence rows={2} maxLength={8192} value={bindings} onChange={event => { setBindings(event.target.value); localize.reset(); preview.reset() }} />
    <Button disabled={!attempt} busy={localize.isPending} onClick={() => localize.mutate(undefined)}>Compare with the source</Button>
    <WriteError error={localize.error} />
    {localize.data ? <Raw label="Where the behaviour diverges" value={localize.data} /> : null}
    <TextArea label="Changed input or optional steps (JSON)" evidence rows={2} maxLength={4096} value={changes} onChange={event => { setChanges(event.target.value); preview.reset() }} />
    <Button disabled={!attempt} busy={preview.isPending} onClick={() => preview.mutate(undefined)}>Preview variants</Button>
    <WriteError error={preview.error} />
    {preview.data ? <><Raw label="Exact variants" value={preview.data.body} /><Button busy={execute.isPending} onClick={() => { if (preview.data) execute.mutate(preview.data) }}>Run these variants</Button></> : null}
    <WriteError error={execute.error} />
    {execute.data ? <Raw label="Variant results" value={execute.data} /> : null}
  </div></details></Panel>
}
