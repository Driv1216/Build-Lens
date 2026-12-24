import { useState } from 'react'
import { useSearchParams } from 'react-router'
import { useQuery, type UseInfiniteQueryResult } from '@tanstack/react-query'
import { getBuildPart, postBuildPart, type OperatorSession, type RunView, type VerificationSession, type VerificationSummary, type VerificationView } from '../../api/build'
import { keys } from '../../api/keys'
import { pollInterval } from '../../api/query'
import { useLedger } from '../../project/stages'
import { ApprovalSheet, AsyncView, Button, DataTable, Panel, StatusWord, Verdict, type ApprovalRequest } from '../../ui'
import { phrase, plural, useWrite, when } from '../operator/paired'
import { CursorTable, Raw, WriteError } from '../operator/parts'
import { unfinishedWorkflow, useWorkflows } from '../runtime/useWorkflows'
import { WorkflowPanel } from '../runtime/WorkflowPanel'
import { PrepareVerification } from './PrepareVerification'
import { Report } from './Report'
import { runKey } from './useRun'
import { outcomeWord, reportWord, sessionWord } from './words'

type Sessions = UseInfiniteQueryResult<VerificationSummary[]>

export function Verification({ session, view, sessions }: { session: OperatorSession; view: RunView; sessions: Sessions }) {
  const { state } = view
  const [params, setParams] = useSearchParams()
  const [preparing, setPreparing] = useState(false)
  const selected = params.get('verification')
  const choose = (id: string | null) => setParams(previous => {
    const next = new URLSearchParams(previous)
    if (id) next.set('verification', id)
    else next.delete('verification')
    return next
  })
  const ready = state.status === 'ready_for_verification'
  return <div className="stack">
    <Panel title="Sessions" actions={ready && !preparing ? <Button variant={sessions.data?.length ? 'secondary' : 'primary'} onClick={() => setPreparing(true)}>Prepare a session</Button> : null}>
      <CursorTable query={sessions} loading="Loading sessions…" caption="Verification sessions of this Build, newest first. Failed and abandoned ones stay listed." rowKey={item => item.id} selectedKey={selected ?? undefined}
        empty={ready ? 'No session yet. Prepare one to say exactly what must be shown.' : 'No session yet. One can be prepared when every task is implemented.'} columns={[
          { id: 'created', header: 'Created', cell: item => <Button variant="quiet" className="cell-button" onClick={() => choose(item.id)}>{when(item.created_at)}</Button> },
          { id: 'result', header: 'Result', cell: item => { const { word, tone } = item.report_status ? reportWord(item.report_status) : sessionWord(item.status); return <StatusWord tone={tone}>{word}</StatusWord> } },
          { id: 'candidate', header: 'Candidate', cell: item => item.checkpoint === state.checkpoint ? 'Current' : 'Earlier' },
        ]} />
    </Panel>
    {preparing ? <PrepareVerification session={session} view={view} onClose={() => setPreparing(false)} onPrepared={id => { setPreparing(false); choose(id) }} /> : null}
    {selected ? <Session key={selected} session={session} view={view} id={selected} /> : null}
  </div>
}

function Session({ session, view, id }: { session: OperatorSession; view: RunView; id: string }) {
  const { project } = session
  const { run } = view.state.grant
  const [opened] = useState(() => Date.now())
  const query = useQuery({
    queryKey: runKey(project, run, 'verification', id), queryFn: ({ signal }) => getBuildPart<VerificationView>(project, run, `verification/${encodeURIComponent(id)}`, signal),
    refetchInterval: latest => latest.state.data?.state.pending_batch ? Math.max(2000, pollInterval(Date.now() - opened)) : false,
  })
  return <AsyncView query={query} loading="Loading the session…" errorTitle="This session could not be opened.">
    {value => <SessionDetail session={session} view={view} value={value} />}
  </AsyncView>
}

function SessionDetail({ session, view, value }: { session: OperatorSession; view: RunView; value: VerificationView }) {
  const { state } = value
  const { run, revision } = { run: view.state.grant.run, revision: view.state.checkpoint }
  const { project } = session
  const jobs = useLedger(project).data?.jobs_enabled ?? false
  const [review, setReview] = useState(false)
  const managed = useWorkflows(project, run, state.id).data?.some(unfinishedWorkflow) ?? false
  const step = useWrite(({ action, confirmation }: { action: 'approve' | 'advance' | 'recover' | 'batch'; confirmation?: string }) =>
    postBuildPart(session, run, `verification/${encodeURIComponent(state.id)}/${action}`, { generation: state.generation, request: crypto.randomUUID(), ...(confirmation ? { confirmation } : {}) }),
  { changed: [runKey(project, run), keys.jobs(project)] })
  const report = state.report
  const current = state.scope.checkpoint === revision
  const done = new Set(state.receipts.map(receipt => receipt.check)).size
  const left = Math.max(0, state.checks.length - done)
  const word = sessionWord(state.status)
  const waiting = Boolean(state.pending_batch)
  return <Panel title="Session">
    <div className="stack">
      {report ? <Report report={report} obligations={state.obligations} /> : <Verdict tone={word.tone} status={waiting ? 'Checks are queued' : word.word} gaps={left}
        reason={waiting ? 'The remaining checks run as background jobs, one at a time. They continue if you leave this page or the API restarts.'
          : `${done} of ${plural(state.checks.length, 'check')} recorded a result. There is no verdict until the session finishes.`} />}
      {!current ? <p className="notice notice-warn">This session covers an earlier candidate. It says nothing about the current one.</p> : null}
      <WriteError error={step.error} title="The step was refused." />
      {managed ? <p className="muted">A workflow runs this session. Continue or cancel it below.</p> : <div className="step-actions">
        {state.status === 'approval_required' ? <Button variant="primary" onClick={() => setReview(true)}>Review the checks</Button> : null}
        {state.status === 'approved' ? <>
          <Button variant="primary" busy={step.isPending} onClick={() => step.mutate({ action: 'advance' })}>{left ? 'Run the next check' : 'Finish the report'}</Button>
          {jobs && left ? <><Button busy={step.isPending} onClick={() => step.mutate({ action: 'batch' })}>Run the rest in the background</Button>
            <span className="muted">Survives a restart. It is not faster.</span></> : null}</> : null}
        {state.status === 'running' && !waiting ? <><Button busy={step.isPending} onClick={() => step.mutate({ action: 'recover', confirmation: value.recovery_confirmation })}>Recover the interrupted check</Button>
          <span className="muted">Use this only when no check is running.</span></> : null}
      </div>}
      <Checks state={state} />
      <Raw label="Complete session record" value={state} />
      <WorkflowPanel key={state.id} project={project} nativeRun={run} revision={revision} definition="verification_repair" verification={state.id} operator={session} confirmation={value.confirmation} changed={runKey(project, run)} />
    </div>
    <ApprovalSheet request={review ? checksRequest(state, value.confirmation) : null} approveLabel="Approve these checks" busy={step.isPending} error={step.error}
      onClose={() => { setReview(false); step.reset() }} onApprove={confirmation => step.mutate({ action: 'approve', confirmation }, { onSuccess: () => setReview(false) })} />
  </Panel>
}

const KINDS: Record<string, string> = {
  workload_claim: 'A claim by the program', supervised_execution: 'Observed exit status', controlled_check: 'Controlled check', independent_probe: 'Independent probe',
}
const CLASSES: Record<string, string> = {
  fail_to_pass: 'Failed on the baseline', new_target: 'Target is new', stable_pass: 'Also passed on the baseline', regression: 'Passed on the baseline',
  preexisting_failure: 'Also failed on the baseline', unresolved_or_conflicting: 'Baseline result unclear',
}

function Checks({ state }: { state: VerificationSession }) {
  // Receipts name a check by digest, which the client does not compute; the report links them by obligation.
  return <>
    <DataTable caption="What this session was asked to show" rows={state.checks} rowKey={item => item.id} empty="No checks." columns={[
      { id: 'property', header: 'Obligation', cell: item => item.obligation.property },
      { id: 'kind', header: 'Evidence', cell: item => KINDS[item.evidence_kind] ?? phrase(item.evidence_kind) },
      { id: 'required', header: 'Needed', cell: item => item.obligation.mandatory ? 'Mandatory' : 'Supplemental' },
      { id: 'definition', header: 'Definition', cell: item => <Raw label="Exact check" value={item.parameters ?? item} /> },
    ]} />
    {state.receipts.length ? <DataTable caption="Signed receipts" rows={state.receipts} rowKey={item => item.id} empty="" columns={[
      { id: 'id', header: 'Receipt', cell: item => <code title={item.id}>{item.id.slice(0, 8)}</code> },
      { id: 'outcome', header: 'Outcome', cell: item => { const { word, tone } = outcomeWord(item.outcome); return <StatusWord tone={tone}>{word}</StatusWord> } },
      { id: 'baseline', header: 'Before the change', cell: item => item.classification ? CLASSES[item.classification] ?? phrase(item.classification) : 'Not recorded' },
      { id: 'end', header: 'Run', cell: item => phrase(item.termination) },
    ]} /> : null}
  </>
}

function checksRequest(state: VerificationSession, digest: string): ApprovalRequest {
  const covered = new Set(state.checks.map(check => check.obligation.id))
  const missing = state.obligations.filter(item => item.mandatory && !covered.has(item.id))
  return {
    title: 'Approve these checks', digest,
    effect: <p>Runs {plural(state.checks.length, 'check')} on the baseline and on the candidate, in the sandbox. Your checkout does not change.</p>,
    scope: [
      { label: 'Checks', value: <ul>{state.checks.map(check => <li key={check.id}>{check.obligation.property}</li>)}</ul> },
      { label: 'Impact review', value: state.scope.material_impact_resolved ? 'Recorded for the exact changed files' : 'Not recorded, so the result cannot be "verified"' },
    ],
    notProven: [
      ...missing.map(item => `No check covers this mandatory obligation: ${item.property}.`),
      'That behaviour outside these checks is unchanged.', 'That the expected values you entered are themselves right.',
    ],
  }
}
