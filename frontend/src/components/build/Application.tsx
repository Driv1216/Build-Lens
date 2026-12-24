import { useState } from 'react'
import { useSearchParams } from 'react-router'
import type { UseInfiniteQueryResult } from '@tanstack/react-query'
import { postBuildPart, type Answers, type ApplicationPreview, type Journal, type OperatorSession, type RunView, type VerificationSummary } from '../../api/build'
import { keys } from '../../api/keys'
import { ApprovalSheet, Button, ErrorNotice, Loading, Panel, SelectField, StatusWord, TextArea, TextField, type ApprovalRequest } from '../../ui'
import { plural, useWrite, when } from '../operator/paired'
import { WriteError } from '../operator/parts'
import { ApplicationRecord, FileChanges } from './ApplicationRecord'
import { runKey } from './useRun'
import { blockerText, regressionText, reportWord } from './words'

const usable = (item: VerificationSummary) => item.status === 'complete' && (item.report_status === 'verified' || item.report_status === 'partially_verified')

/** Preview, answer what stands in the way, then approve one exact change to the checkout. */
export function ApplicationTab({ session, view, sessions }: { session: OperatorSession; view: RunView; sessions: UseInfiniteQueryResult<VerificationSummary[]> }) {
  const { state } = view
  const [params, setParams] = useSearchParams()
  const applied = state.application?.execution
  const execution = applied ?? params.get('application')
  const choose = (id: string) => setParams(previous => { const next = new URLSearchParams(previous); next.set('application', id); return next }, { replace: true })
  const candidates = sessions.data?.filter(item => usable(item) && item.checkpoint === state.checkpoint) ?? []
  // While the write is under way there is no record to read yet.
  const [starting, setStarting] = useState<string | null>(null)
  const asked = params.get('verification')
  const verification = candidates.find(item => item.id === asked) ?? candidates[0]
  return <div className="stack">
    {execution && execution !== starting ? <ApplicationRecord key={execution} session={session} run={state.grant.run} execution={execution} /> : null}
    {applied ? null : <Panel title="Apply to your checkout">
      {sessions.error && !sessions.data ? <ErrorNotice error={sessions.error} onRetry={() => void sessions.refetch()} /> : !sessions.data ? <Loading>Loading sessions…</Loading>
        : state.status !== 'ready_for_verification' || !verification ? <p className="muted">Nothing can be applied yet. It needs a finished session for the current candidate that is verified or partially verified.</p>
        : <div className="stack">
          {candidates.length > 1 ? <SelectField label="Verification session" value={verification.id} onChange={event => setParams(previous => { const next = new URLSearchParams(previous); next.set('verification', event.target.value); return next }, { replace: true })}>
            {candidates.map(item => <option key={item.id} value={item.id}>{when(item.created_at)}, {reportWord(item.report_status!).word}</option>)}</SelectField> : null}
          <Apply key={`${verification.id}/${state.generation}`} session={session} view={view} verification={verification}
            onStart={id => { setStarting(id); choose(id) }} onSettled={() => setStarting(null)} />
        </div>}
    </Panel>}
    {applied ? null : <OpenRecord onOpen={choose} />}
  </div>
}

/** The server does not list applications, so one started elsewhere is opened by the ID it reported. */
function OpenRecord({ onOpen }: { onOpen: (id: string) => void }) {
  return <details><summary>Open an interrupted application by ID</summary>
    <form className="form-row" onSubmit={event => { event.preventDefault(); onOpen(String(new FormData(event.currentTarget).get('id')).trim()) }}>
      <TextField name="id" label="Application ID" evidence required maxLength={36} hint="Also in the address of the page that started it." />
      <Button type="submit" className="align-end">Open</Button>
    </form></details>
}

const answered = ({ explanations }: Answers) => Object.fromEntries(Object.entries(explanations).map(([key, value]) => [key, value.trim()]).filter(([, value]) => value))

function Apply({ session, view, verification, onStart, onSettled }: {
  session: OperatorSession; view: RunView; verification: VerificationSummary; onStart: (id: string) => void; onSettled: () => void
}) {
  const { project } = session
  const { run } = view.state.grant
  const [answers, setAnswers] = useState<Answers>({ explanations: {}, accept_partially_verified: false })
  const [quiet, setQuiet] = useState(false)
  const [open, setOpen] = useState(false)
  const preview = useWrite(async (value: Answers) => ({
    answers: value, ...await postBuildPart<ApplicationPreview>(session, run, `application/preview/${verification.id}`, { ...value, explanations: answered(value) }),
  }), { changed: [], onSuccess: () => setQuiet(false) })
  const apply = useWrite(({ request, value }: { request: string; value: NonNullable<typeof preview.data> }) => postBuildPart<Journal>(session, run, 'application', {
    ...value.answers, explanations: answered(value.answers), generation: value.proposal.generation, request, confirmation: value.confirmation, verification: verification.id, quiescent: true,
  }), { changed: [runKey(project, run), keys.paired(project, 'builds')], onSuccess: () => setOpen(false) })
  const value = preview.data
  const contradictions = value?.proposal.evidence?.contradictions ?? []
  const partial = value?.proposal.evidence?.status === 'partially_verified'
  const changed = value !== undefined && JSON.stringify(value.answers) !== JSON.stringify(answers)
  const explain = (receipt: string, text: string) => setAnswers(current => ({ ...current, explanations: { ...current.explanations, [receipt]: text } }))

  return <div className="stack">
    {!value ? <><p>Compares the candidate with the files in your checkout now. It changes nothing.</p>
      <Button variant="primary" className="align-start" busy={preview.isPending} onClick={() => preview.mutate(answers)}>Preview the change</Button></> : null}
    <WriteError error={preview.error} title="There is no change to preview." />
    {value ? <>
      <FileChanges rows={value.proposal.rows} caption="Changes to your checkout" />
      {value.proposal.directories?.length ? <p className="muted">Creates {plural(value.proposal.directories.length, 'folder')}: {value.proposal.directories.join(', ')}</p> : null}
      <Evidence evidence={value.proposal.evidence} />
      {value.blockers.length ? <div className="notice notice-warn"><p className="notice-title">This cannot be approved yet.</p>
        <ul>{[...new Set(value.blockers.map(item => blockerText(item.code)))].map(text => <li key={text}>{text}</li>)}</ul></div> : null}
      {contradictions.map(item => <TextArea key={item.receipt} rows={3} minLength={20} maxLength={1000} value={answers.explanations[item.receipt] ?? ''} onChange={event => explain(item.receipt, event.target.value)}
        label={<>Why receipt <code>{item.receipt.slice(0, 8)}</code> does not stop this change</>} hint={`It contradicted the obligation "${item.obligation || 'unknown'}". 20 to 1000 characters, kept with the application.`} />)}
      {partial ? <label className="check"><input type="checkbox" checked={answers.accept_partially_verified} onChange={event => setAnswers(current => ({ ...current, accept_partially_verified: event.target.checked }))} />
        I accept a result that is only partially verified.</label> : null}
      {changed || value.blockers.length ? <Button className="align-start" busy={preview.isPending} disabled={!changed || contradictions.some(item => (answers.explanations[item.receipt]?.trim().length ?? 0) < 20)} onClick={() => preview.mutate(answers)}>Update the preview</Button> : <>
        <label className="check"><input type="checkbox" checked={quiet} onChange={event => setQuiet(event.target.checked)} />
          My editors and Git commands are stopped until this finishes.</label>
        <div className="row"><Button variant="primary" disabled={!quiet || !value.confirmation} onClick={() => setOpen(true)}>Review and apply</Button>
          <Button variant="quiet" busy={preview.isPending} onClick={() => preview.mutate(answers)}>Compare again</Button></div></>}
    </> : null}
    {open ? null : <WriteError error={apply.error} title="The change was refused." />}
    <ApprovalSheet request={open && value?.confirmation ? applyRequest(value, value.confirmation) : null} approveLabel="Apply to my checkout" busy={apply.isPending} error={apply.error}
      onClose={() => setOpen(false)} onApprove={() => {
        if (!value) return
        // The ID goes into the address first, so a lost answer or a reload can still find the record.
        const request = crypto.randomUUID()
        onStart(request)
        apply.mutate({ request, value }, { onSettled })
      }} />
  </div>
}

function Evidence({ evidence }: { evidence: ApplicationPreview['proposal']['evidence'] }) {
  if (!evidence) return <p className="muted">This preview does not describe its evidence.</p>
  const { word, tone } = reportWord(evidence.status)
  return <dl className="record">
    <dt>Result</dt><dd><StatusWord tone={tone}>{word}</StatusWord></dd>
    <dt>Repository checks</dt><dd>{regressionText(evidence.regression).word}</dd>
    {evidence.preserved_only?.length ? <><dt>Only shown unchanged</dt><dd>{evidence.preserved_only.join(', ')}</dd></> : null}
    <dt>Sessions for it</dt><dd>{plural(evidence.sessions?.length ?? 0, 'session')}, {plural(evidence.contradictions?.length ?? 0, 'contradicting receipt')}</dd>
  </dl>
}

function applyRequest(value: ApplicationPreview, digest: string): ApprovalRequest {
  const { rows, root, evidence, assumption } = value.proposal
  const regression = regressionText(evidence?.regression)
  return {
    title: 'Apply this change to your checkout', digest,
    effect: <p>Writes {plural(rows.length, 'file')} into your repository. The versions they replace are kept, and nothing is committed.</p>,
    scope: [
      { label: 'Checkout', value: <code>{root}</code> },
      { label: 'Files', value: <FileChanges rows={rows} /> },
      { label: 'Result', value: evidence ? reportWord(evidence.status).word : 'Not described' },
      { label: 'Condition', value: assumption },
    ],
    notProven: [
      ...(evidence?.status === 'partially_verified' ? ['At least one new behaviour was not shown to have failed before the change.'] : []),
      ...(evidence?.contradictions?.length ? [`${plural(evidence.contradictions.length, 'receipt')} contradicted this candidate. You explained why that does not stop it.`] : []),
      ...(evidence?.regression?.status === 'executed' ? [] : [`The repository's own checks. ${regression.word}`]),
      'Behaviour that no check of this session covers.',
      'That all files change at once. An interruption can leave some written; this page can then finish or undo them.',
    ],
  }
}
