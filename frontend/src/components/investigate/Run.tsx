import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router'
import { advanceInvestigation, approveInvestigation, controlInvestigation, getInvestigation, previewInvestigation, type ExactPreview, type Investigation } from '../../api/investigations'
import { useProject } from '../../project/context'
import { ApprovalSheet, Button, ErrorNotice, Loading, Panel, Verdict, type ApprovalRequest } from '../../ui'
import { CodeList, Disclosure } from '../evidence/Codes'
import { measured, plural, when } from '../evidence/format'
import { ReadView } from '../evidence/ReadView'
import { useLink } from '../evidence/useLink'
import { visible } from '../evidence/visible'
import { WorkflowPanel } from '../runtime/WorkflowPanel'
import { Findings } from './Findings'
import { Report } from './Report'
import { runKey, runsKey } from './runKeys'
import { ENDED, STATUS, stopText } from './words'

export function Run({ id }: { id: string }) {
  const { projectId } = useProject()
  const query = useQuery({ queryKey: runKey(projectId, id), queryFn: ({ signal }) => getInvestigation(projectId, id, signal) })
  return <ReadView query={query} loading="Opening the investigation…" errorTitle="The investigation could not be opened.">{state => <Workspace state={state} />}</ReadView>
}

function Workspace({ state }: { state: Investigation }) {
  const { projectId, snapshotId, choose } = useProject()
  const client = useQueryClient()
  const link = useLink()
  const [stopped, setStopped] = useState<{ error: unknown } | null>(null)
  const [managed, setManaged] = useState(false)
  const key = runKey(projectId, state.id)
  const store = (next: Investigation) => {
    client.setQueryData(runKey(projectId, next.id), next)
    if (next.status !== state.status) void client.invalidateQueries({ queryKey: runsKey(projectId), exact: true })
  }
  const control = useMutation({
    // Stopping may race a step that has just been stored, so it acts on the newest checkpoint.
    mutationFn: async (command: 'pause' | 'resume' | 'cancel' | 'skip') => controlInvestigation(projectId, command === 'skip' ? state : await getInvestigation(projectId, state.id), command),
    onSuccess: next => { setStopped(null); store(next) },
    onError: () => client.invalidateQueries({ queryKey: key, exact: true }),
  })
  const busy = control.isPending

  useEffect(() => {
    if (state.status !== 'running' || stopped || busy || managed) return
    const controller = new AbortController()
    // One bounded step at a time. Leaving the page stops the step and starts no other.
    const timer = window.setTimeout(() => {
      // A read that started earlier must not replace the result of this step.
      void client.cancelQueries({ queryKey: runKey(projectId, state.id), exact: true })
      advanceInvestigation(projectId, state, controller.signal).then(next => {
        if (controller.signal.aborted) return
        client.setQueryData(runKey(projectId, next.id), next)
        if (next.status !== 'running') void client.invalidateQueries({ queryKey: runsKey(projectId), exact: true })
        else if (next.checkpoint === state.checkpoint) setStopped({ error: null })
      }).catch((error: unknown) => { if (!controller.signal.aborted) setStopped({ error }) })
    }, 150)
    return () => { window.clearTimeout(timer); controller.abort() }
  }, [projectId, client, state, stopped, busy, managed])

  function resume() {
    void client.invalidateQueries({ queryKey: key, exact: true }).then(() => setStopped(null))
  }
  const status = STATUS[state.status] ?? { tone: 'warn' as const, text: state.status.replaceAll('_', ' '), reason: 'This state is not known to this page.' }
  const reason = state.report && state.status === 'completed' ? stopText(state.report.stop_reason) : status.reason
  const elsewhere = Boolean(snapshotId) && state.intent.snapshot_id !== snapshotId
  return <>
    <div className="subject"><h2>{visible(state.intent.question)}</h2></div>
    {elsewhere ? <div className="notice"><p className="notice-title">This investigation reads another snapshot.</p><p>Its evidence and line numbers belong to that one.</p>
      <div className="row"><Button onClick={() => choose(state.intent.snapshot_id)}>Show that snapshot</Button></div></div> : null}
    <Verdict tone={status.tone} status={status.text} reason={reason} gaps={state.limits.length}>
      <CodeList codes={state.limits} />
      <Usage state={state} />
      {managed ? null : <div className="row">
        {state.status === 'running' && !stopped ? <><Loading>Working…</Loading><Button disabled={busy} onClick={() => control.mutate('pause')}>Pause</Button></> : null}
        {state.status === 'running' && stopped ? <Button variant="primary" onClick={resume}>Continue</Button> : null}
        {state.status === 'paused' ? <Button variant="primary" busy={busy} onClick={() => control.mutate('resume')}>Resume</Button> : null}
        {ENDED.includes(state.status) ? <Link to={link('explain', { kind: 'investigation', run: state.id })}>Explain this investigation</Link>
          : <Button variant="quiet" disabled={busy} onClick={() => control.mutate('cancel')}>Stop for good</Button>}
      </div>}
      <p className="muted">The symptom is your observation. Only the source was read, so nothing here was seen happening.</p>
    </Verdict>
    {stopped ? stopped.error ? <ErrorNotice error={stopped.error} title="A step failed, so the investigation is waiting." onRetry={resume} /> : <p className="notice notice-warn">The last step changed nothing, so the investigation is waiting.</p> : null}
    {control.error ? <ErrorNotice error={control.error} title="That did not work. The page shows the newest state." /> : null}
    {state.status === 'awaiting_approval' ? <Approval state={state} managed={managed} skipping={busy} onSkip={() => control.mutate('skip')} onDone={store} /> : null}
    <Findings state={state} />
    {state.report ? <Report state={state} report={state.report} /> : null}
    {managed ? <Workflow state={state} onAdvance={() => void client.invalidateQueries({ queryKey: key })} />
      : ENDED.includes(state.status) ? null : <Disclosure label="Run it as a recorded workflow"><p>A workflow records every step and can recover after an interruption. You start each step yourself, and this page stops working by itself.</p>
        <div className="row"><Button onClick={() => setManaged(true)}>Use a workflow</Button></div></Disclosure>}
  </>
}

function Workflow({ state, onAdvance }: { state: Investigation; onAdvance: () => void }) {
  const { projectId } = useProject()
  const preview = usePreview(state)
  return <WorkflowPanel project={projectId} nativeRun={state.id} revision={state.intent.snapshot_id} definition="investigation" confirmation={preview.data?.digest} onAdvance={onAdvance} />
}

function Usage({ state }: { state: Investigation }) {
  const { effective_profile: limit, usage, checkpoint } = state
  // Before the first step the ledger is empty, and nothing has been used.
  const used = (name: string) => usage[name] ?? (checkpoint === 0 ? 0 : null)
  const time = used('active_ms')
  return <p className="facts-line"><span>{measured(used('native_attempts'))} of {plural(limit.native_attempts, 'step')}</span>
    {limit.model_attempts ? <span>{measured(used('model_attempts'))} of {plural(limit.model_attempts, 'model request')}</span> : <span>no model</span>}
    <span>{time === null ? 'time not measured' : `${Math.ceil(time / 1000)} of ${limit.active_ms / 1000} seconds of work`}</span></p>
}

const usePreview = (state: Investigation) => {
  const { projectId } = useProject()
  return useQuery({ queryKey: runKey(projectId, state.id, 'preview', state.checkpoint), enabled: state.status === 'awaiting_approval', queryFn: ({ signal }) => previewInvestigation(projectId, state.id, signal) })
}

function Approval({ state, managed, skipping, onSkip, onDone }: { state: Investigation; managed: boolean; skipping: boolean; onSkip: () => void; onDone: (state: Investigation) => void }) {
  const { projectId } = useProject()
  const client = useQueryClient()
  const [open, setOpen] = useState(false)
  const preview = usePreview(state)
  const approve = useMutation({
    mutationFn: (digest: string) => approveInvestigation(projectId, state, digest),
    onSuccess: next => { setOpen(false); onDone(next) },
    onError: () => client.invalidateQueries({ queryKey: runKey(projectId, state.id) }),
  })
  return <Panel title="A request to a model">
    <p>The model gets the evidence found so far and may suggest what to look at next. Each request needs its own approval.</p>
    {preview.error ? <ErrorNotice error={preview.error} title="The request could not be prepared." onRetry={() => void preview.refetch()} /> : preview.data ? <Sent preview={preview.data} /> : <Loading>Preparing the exact request…</Loading>}
    {managed ? <p className="muted">Approve it in the workflow below.</p> : <div className="row"><Button variant="primary" disabled={!preview.data || skipping} onClick={() => { approve.reset(); setOpen(true) }}>Review and approve</Button>
      <Button busy={skipping} onClick={onSkip}>Go on without a model</Button></div>}
    <ApprovalSheet request={open && preview.data ? request(preview.data) : null} approveLabel="Send this request once" busy={approve.isPending} error={approve.error} onApprove={digest => approve.mutate(digest)} onClose={() => setOpen(false)} />
  </Panel>
}

function Sent({ preview }: { preview: ExactPreview }) {
  return <Disclosure label="Exactly what is sent"><pre className="investigate-record" tabIndex={0} role="region" aria-label="Exactly what is sent">{visible(preview.canonical)}</pre></Disclosure>
}

function request(preview: ExactPreview): ApprovalRequest {
  return {
    title: 'Send this request to a model', digest: preview.digest,
    effect: <><p>One request goes to {preview.provider}, once.</p><Sent preview={preview} /></>,
    scope: [{ label: 'Model', value: <code>{visible(preview.model)}</code> }, { label: 'Destination', value: <code>{visible(preview.destination)}</code> },
      { label: 'Size', value: plural(new TextEncoder().encode(preview.canonical).length, 'byte') },
      ...preview.expires_at ? [{ label: 'Valid until', value: when(new Date(preview.expires_at * 1000).toISOString()) }] : []],
    notProven: ['That the answer is right. It is kept as an interpretation, apart from what was found in the source.'],
  }
}
