import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { getExplanationConfig, getPinned, listExplanations, pinTrace, planExplanation, runExplanation, type ExplanationPlan, type ExplanationRun, type FlowTrace } from '../../api/flow'
import { ApiError } from '../../api/http'
import { keys } from '../../api/keys'
import { useProject } from '../../project/context'
import { ApprovalSheet, AsyncView, Button, Digest, ErrorNotice, StatusWord } from '../../ui'
import { CodeList, Disclosure } from '../evidence/Codes'
import { plural, sentence, when } from '../evidence/format'
import { ModelText } from '../evidence/ModelText'
import { visible } from '../evidence/visible'
import { StepCite } from './StepCite'

type Request = { entry: string; direction: 'forward' | 'backward'; depth: number }

/**
 * What a model says about one saved trace. Preparing sends nothing, and one approval sends one
 * request. The text is checked against the trace and is never used as evidence.
 */
export function Explanation({ trace, request }: { trace: FlowTrace; request: Request }) {
  const { projectId, snapshotId } = useProject()
  const client = useQueryClient()
  const digest = trace.trace_digest
  const key = keys.analysis(projectId, snapshotId, 'pinned-trace', digest)
  const saved = useQuery({
    queryKey: key,
    queryFn: ({ signal }) => getPinned(projectId, snapshotId, digest, signal).catch((error: unknown) => {
      if (error instanceof ApiError && error.code === 'FLOW_TRACE_NOT_FOUND') return null
      throw error
    }),
  })
  const save = useMutation({
    mutationFn: () => pinTrace(projectId, snapshotId, request.entry, request.direction, request.depth),
    onSuccess: () => client.invalidateQueries({ queryKey: key }),
  })
  return <div className="stack">
    <AsyncView query={saved} loading="Checking whether this trace is saved…" errorTitle="The saved trace could not be checked.">{value => <>
      {value?.status === 'current' ? null : <>
        {value?.status === 'integrity_failed' ? <div className="notice notice-fail" role="alert"><p className="notice-title">The saved copy of this trace failed verification.</p><CodeList codes={value.failures} /></div> : null}
        {value?.status === 'stale' ? <div className="notice notice-warn"><p className="notice-title">The saved copy of this trace is out of date.</p><CodeList codes={value.freshness_reasons} /></div> : null}
        <p>Save this trace first. An explanation belongs to one exact trace, so that its statements can be checked.</p>
        <div className="row"><Button busy={save.isPending} onClick={() => save.mutate()}>Save this trace</Button><span className="muted">Nothing is sent to a model.</span></div>
        {save.error ? <ErrorNotice error={save.error} title="The trace could not be saved." /> : null}
      </>}
      {value?.status === 'current' ? <Runs key={digest} trace={trace} /> : null}
    </>}</AsyncView>
    <Disclosure label="Trace record"><div>Trace <Digest value={digest} label="trace digest" /></div><p>{sentence(trace.verification)}, <code>{trace.contract}</code></p></Disclosure>
  </div>
}

function Runs({ trace }: { trace: FlowTrace }) {
  const { projectId, snapshotId } = useProject()
  const client = useQueryClient()
  const digest = trace.trace_digest
  const key = keys.analysis(projectId, snapshotId, 'explanations', digest)
  const [reviewing, setReviewing] = useState(false)
  const config = useQuery({ queryKey: keys.analysis(projectId, snapshotId, 'explanation-config'), queryFn: ({ signal }) => getExplanationConfig(projectId, snapshotId, signal) })
  const runs = useQuery({ queryKey: key, queryFn: ({ signal }) => listExplanations(projectId, snapshotId, digest, signal) })
  const plan = useMutation({ mutationFn: () => planExplanation(projectId, snapshotId, digest), onSuccess: () => setReviewing(true) })
  const run = useMutation({ mutationFn: (value: ExplanationPlan) => runExplanation(projectId, snapshotId, value), onSuccess: () => setReviewing(false), onSettled: () => client.invalidateQueries({ queryKey: key }) })
  const latest = run.data ?? runs.data?.items[0] ?? null
  return <>
    {latest ? <Result run={latest} trace={trace} /> : <AsyncView query={runs} loading="Loading explanations…">{() => <p>No model has explained this trace.</p>}</AsyncView>}
    <AsyncView query={config} loading="Reading the model settings…">{value => <>
      <p>{value.enabled ? <>A new explanation would be written by {value.provider}, <code>{visible(value.model)}</code>.</> : 'Explanations are turned off on this server, so nothing can be sent.'} <span className="muted">{value.retention_note}</span></p>
      {value.enabled ? <div className="row"><Button busy={plan.isPending} onClick={() => { run.reset(); plan.mutate() }}>Prepare a request</Button><span className="muted">Preparing sends nothing.</span></div> : null}
    </>}</AsyncView>
    {plan.error ? <ErrorNotice error={plan.error} title="The request could not be prepared." /> : null}
    <ApprovalSheet request={reviewing && plan.data ? approval(plan.data) : null} approveLabel="Send this request" busy={run.isPending} error={run.error}
      onApprove={() => run.mutate(plan.data!)} onClose={() => setReviewing(false)} />
  </>
}

function approval(plan: ExplanationPlan) {
  return {
    title: 'Send this trace to a model', digest: plan.plan_digest,
    effect: <p>One request goes to {plan.provider}, <code>{visible(plan.model)}</code>. {plan.retention_note}</p>,
    scope: [
      { label: 'Trace', value: `${plural(plan.package.steps, 'step')}${plan.package.truncated ? ', cut to fit' : ''}` },
      { label: 'Source', value: plural(plan.package.excerpts, 'verified excerpt') },
      { label: 'Request size', value: plural(plan.request_bytes, 'byte') },
      { label: 'Valid until', value: when(plan.expires_at) },
    ],
    notProven: ['Statements are checked against the trace, not against a running program.'],
  }
}

function Result({ run, trace }: { run: ExplanationRun; trace: FlowTrace }) {
  return <section aria-label="Explanation" className="stack">
    <ModelText source={run.returned_model ? visible(run.returned_model) : 'model not recorded'}>
      {run.claims.length ? <ol className="statements">{run.claims.map(claim => <li key={claim.claim_digest} className="effect">
        <div className="statement-line"><p>{visible(claim.text)}</p><span className="row">{claim.steps.map(id => <StepCite key={id} trace={trace} id={id} />)}</span></div></li>)}</ol>
        : <p>No statement passed the check against the trace.</p>}
      {run.unknowns.length ? <section><h3>What the model said it could not tell</h3><ul>{run.unknowns.map(text => <li key={text}>{visible(text)}</li>)}</ul></section> : null}
    </ModelText>
    <p className="muted">A kept statement agrees with the trace. That does not show how the program behaves when it runs.</p>
    <p><StatusWord tone={run.outcome === 'accepted' ? 'ok' : 'warn'}>{sentence(run.outcome ?? run.state)}</StatusWord> {plural(run.claims.length, 'statement')} kept, {run.rejection_codes.length} rejected, {plural(run.requests_sent, 'request')} sent.</p>
    {run.rejection_codes.length ? <Disclosure label="Why statements were rejected"><CodeList codes={run.rejection_codes.map(code => code.replace(/^(claim)(\d+):(.+)$/, '$3:$1 $2'))} /></Disclosure> : null}
  </section>
}
