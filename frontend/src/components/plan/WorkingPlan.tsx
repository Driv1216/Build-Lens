import { useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import type { ImpactOperation } from '../../api/impact'
import { isAbort } from '../../api/http'
import { keys } from '../../api/keys'
import { getPlan, planAction, type Candidate, type PlanState, type Preview, type Retained } from '../../api/planning'
import { useProject } from '../../project/context'
import { useDraft } from '../../session/context'
import { Link } from 'react-router'
import { ApprovalSheet, Button, ErrorNotice, Loading, Panel, StatusWord, TextArea, Verdict, type ApprovalRequest } from '../../ui'
import { CodeList, Disclosure } from '../evidence/Codes'
import { codeSentence } from '../evidence/codeText'
import { plural, sentence, when } from '../evidence/format'
import { ReadView } from '../evidence/ReadView'
import { useLink } from '../evidence/useLink'
import { visible } from '../evidence/visible'
import { operationText } from '../impact/operations'
import { OtherSnapshot } from './OtherSnapshot'
import { PlanDocument } from './PlanDocument'
import { planKey } from './planKeys'
import { STATUS } from './planWords'
import { RevisionPicker } from './RevisionPicker'

const OPEN = ['prepared', 'draft', 'awaiting_outbound']
type Step = { name: 'prepare' | 'preview' | 'generate' | 'draft' | 'publish' | 'confirm'; path: string; data: object }
const WORKING: Record<Step['name'], string> = {
  prepare: 'Collecting evidence from the snapshot…', preview: 'Preparing the request. Nothing is sent…', generate: 'Waiting for the model’s answer…',
  draft: 'Checking the draft…', publish: 'Checking the evidence and publishing…', confirm: 'Analysing the assumed change…',
}

/** The draft of one plan: collect evidence, get a strategy, publish an exact revision. */
export function WorkingPlan({ plan, onRevision }: { plan: string; onRevision: (revision: string | null) => void }) {
  const { projectId } = useProject()
  const client = useQueryClient()
  const controller = useRef<AbortController | null>(null)
  const [preview, setPreview] = useState<Preview | null>(null)
  const query = useQuery({ queryKey: planKey(projectId, plan, 'draft'), queryFn: ({ signal }) => getPlan(projectId, plan, signal), refetchInterval: state => state.state.data?.active ? 2000 : false })
  const refresh = () => client.invalidateQueries({ queryKey: keys.plans(projectId) })
  const step = useMutation({
    mutationFn: ({ path, data }: Step) => {
      controller.current = new AbortController()
      return planAction<unknown>(projectId, plan, path, data, controller.current.signal)
    },
    onSuccess: (value, { name }) => {
      if (name === 'preview') setPreview(value as Preview)
      if (name === 'generate') setPreview(null)
      if (name === 'publish') onRevision((value as Retained).revision?.id ?? (value as { id?: string }).id ?? null)
    },
    onSettled: refresh,
  })
  const cancel = useMutation({ mutationFn: () => planAction(projectId, plan, 'cancel', {}), onSuccess: () => { controller.current?.abort(); setPreview(null) }, onSettled: refresh })
  const run = (name: Step['name'], data: object = {}, path: string = name) => step.mutate({ name, path, data })
  const working = step.isPending ? step.variables.name : null
  const failed = step.error && !isAbort(step.error) && step.variables?.name !== 'generate' ? step.error : null

  return <><RevisionPicker plan={plan} revision="" onRevision={onRevision} />
    <ReadView query={query} loading="Loading the plan…" errorTitle="The plan could not be read.">{state => <>
      <div className="subject"><h2>{visible(state.intent.objective)}</h2></div>
      <OtherSnapshot id={state.intent.snapshot_id} />
      <Standing state={state} working={working} onRun={run} onRevision={onRevision} />
      {working ? <div className="row"><Loading>{WORKING[working]}</Loading><Button variant="quiet" busy={cancel.isPending} onClick={() => cancel.mutate()}>Stop</Button></div>
        : state.active ? <div className="row"><Loading>Another step of this plan is running.</Loading><Button variant="quiet" busy={cancel.isPending} onClick={() => cancel.mutate()}>Stop it</Button></div> : null}
      {failed ? <ErrorNotice error={failed} title="The step did not finish." /> : null}
      {cancel.error ? <ErrorNotice error={cancel.error} title="The step could not be stopped." /> : null}
      <ApprovalSheet request={preview ? approval(preview) : null} approveLabel="Send this request" busy={step.isPending} error={step.variables?.name === 'generate' ? step.error : null}
        onApprove={digest => run('generate', { digest })} onClose={() => setPreview(null)} />
      {state.candidates.length ? <Candidates items={state.candidates} busy={Boolean(working) || state.active} open={OPEN.includes(state.status)} onConfirm={(item, prepare) => run('confirm', { digest: item.digest, prepare }, `candidates/${item.id}/confirm`)} /> : null}
      <PlanDocument content={state} />
      {OPEN.includes(state.status) ? <OwnDraft plan={plan} busy={Boolean(working)} onSubmit={value => run('draft', value)} /> : null}
    </>}</ReadView></>
}

function Standing({ state, working, onRun, onRevision }: { state: PlanState; working: string | null; onRun: (name: Step['name']) => void; onRevision: (revision: string) => void }) {
  const status = STATUS[state.status] ?? { tone: 'warn' as const, text: sentence(state.status), reason: 'This state is not known to this page.' }
  const blocked = Boolean(working) || state.active
  const open = OPEN.includes(state.status)
  const canAsk = open && state.provider_enabled && state.provider_activity.length < 2
  const hasDraft = state.draft.strategies.length > 0
  const publish = <Button key="publish" variant={hasDraft ? 'primary' : 'secondary'} disabled={blocked} onClick={() => onRun('publish')}>Publish this revision</Button>
  const ask = <Button key="ask" variant={hasDraft ? 'secondary' : 'primary'} disabled={blocked} onClick={() => onRun('preview')}>{state.status === 'awaiting_outbound' ? 'Review the request' : hasDraft ? 'Ask the model again' : 'Ask a model for a strategy'}</Button>
  return <Verdict tone={status.tone} status={status.text} reason={status.reason} gaps={state.gaps.length}>
    {state.gaps.length ? <CodeList codes={state.gaps} /> : null}
    <div className="row">
      {state.status === 'new' ? <Button variant="primary" disabled={blocked} onClick={() => onRun('prepare')}>Collect evidence</Button> : null}
      {hasDraft ? [open ? publish : null, canAsk ? ask : null] : [canAsk ? ask : null, open ? publish : null]}
      {state.status === 'published' && state.parent ? <Button variant="primary" onClick={() => onRevision(state.parent!)}>Open the published revision</Button> : null}
    </div>
    {canAsk ? <p className="muted">You see the exact request before anything is sent. {2 - state.provider_activity.length} of 2 requests left.</p> : null}
    {open && !state.provider_enabled ? <p className="muted">No model is set up for planning on this server. You can supply a draft yourself.</p> : null}
    {state.provider_activity.length ? <Disclosure label={plural(state.provider_activity.length, 'request to a model', 'requests to a model')}><ul>{state.provider_activity.map(item =>
      <li key={item.attempt}>{item.provider}, <code>{visible(item.model)}</code>: {item.status === 'completed' ? 'answered' : item.status === 'admitted' ? 'sent, no answer recorded' : sentence(item.status)}</li>)}</ul></Disclosure> : null}
  </Verdict>
}

function approval(preview: Preview): ApprovalRequest {
  return {
    title: 'Send this request to a model', digest: preview.digest,
    effect: <><p>One request goes to {preview.provider}. It asks for strategies and holds the source shown below.</p>
      <Disclosure label="Exactly what is sent"><pre className="plan-record" tabIndex={0} role="region" aria-label="Exactly what is sent">{visible(preview.canonical)}</pre></Disclosure></>,
    scope: [{ label: 'Model', value: <code>{visible(preview.model)}</code> }, { label: 'Destination', value: <code>{visible(preview.destination)}</code> },
      { label: 'Size', value: plural(new TextEncoder().encode(preview.canonical).length, 'byte') },
      ...preview.expires_at ? [{ label: 'Valid until', value: when(new Date(preview.expires_at * 1000).toISOString()) }] : []],
    notProven: ['That the strategies are right. They are checked for form, order and references, and stay marked as model text.'],
  }
}

function Candidates({ items, busy, open, onConfirm }: { items: Candidate[]; busy: boolean; open: boolean; onConfirm: (item: Candidate, prepare: boolean) => void }) {
  return <Panel title="Assumed changes to analyse"><p className="muted">The strategy suggests these exact changes. Analysing one shows what it would affect. No file is changed.</p>
    <ul className="statements">{items.map(item => <CandidateRow key={item.id} item={item} busy={busy} open={open} onConfirm={onConfirm} />)}</ul></Panel>
}

const CANDIDATE: Record<string, string> = { pending: 'Not analysed', confirmed: 'Analysed', unresolved: 'Could not be analysed' }

function CandidateRow({ item, busy, open, onConfirm }: { item: Candidate; busy: boolean; open: boolean; onConfirm: (item: Candidate, prepare: boolean) => void }) {
  const [prepare, setPrepare] = useState(false)
  const link = useLink()
  return <li className="plan-row">
    {item.operations.map((operation, index) => <p key={index}><strong>{visible(operationText(operation as ImpactOperation))}</strong></p>)}
    <p className="statement-meta"><span>{visible(item.locator)}</span><StatusWord tone={item.status === 'confirmed' ? 'ok' : item.status === 'pending' ? 'none' : 'warn'}>{CANDIDATE[item.status] ?? sentence(item.status)}</StatusWord></p>
    {item.status === 'pending' && open ? <div className="row"><Button disabled={busy} onClick={() => onConfirm(item, prepare)}>Analyse this change</Button>
      <label className="check-line"><input type="checkbox" checked={prepare} onChange={event => setPrepare(event.target.checked)} />Prepare the file first if needed</label></div> : null}
    {item.reason ? <p>{codeSentence(item.reason)}</p> : null}
    {item.result ? <p><Link to={link('impact', { report: item.result })}>Open the impact report</Link></p> : null}
    <Disclosure label="Recorded change"><pre className="plan-record" tabIndex={0} role="region" aria-label={`Recorded change in ${item.locator}`}>{visible(JSON.stringify({ operations: item.operations, baseline: item.baseline }, null, 2))}</pre></Disclosure>
  </li>
}

function OwnDraft({ plan, busy, onSubmit }: { plan: string; busy: boolean; onSubmit: (value: object) => void }) {
  const [text, setText] = useDraft(`plan-draft/${plan}`)
  const [problem, setProblem] = useState('')
  function submit() {
    let value: unknown
    try { value = JSON.parse(text) } catch { setProblem('This is not valid JSON.'); return }
    if (typeof value !== 'object' || value === null || Array.isArray(value)) { setProblem('A draft is one JSON object.'); return }
    setProblem('')
    onSubmit(value)
  }
  return <Disclosure label="Supply a draft yourself" open={Boolean(text)}><div className="stack">
    <TextArea label="Draft as JSON" evidence rows={6} value={text} error={problem || undefined} hint="The planning.draft form. It replaces the strategies above and passes the same checks as model text." onChange={event => setText(event.target.value)} />
    <div className="row"><Button disabled={!text || busy} onClick={submit}>Check and use this draft</Button></div></div></Disclosure>
}
