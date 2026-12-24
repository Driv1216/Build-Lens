import { useContext, useState } from 'react'
import { useQuery, type QueryKey } from '@tanstack/react-query'
import type { OperatorSession } from '../../api/build'
import { ApiError } from '../../api/http'
import { createWorkflow, decideWorkflow, getWorkflowDecision, getWorkflowEvents, reviewWorkflowDecision, stepWorkflow, type Workflow, type WorkflowDecision, type WorkflowDefinition, type WorkflowStatus } from '../../api/runtime'
import { SessionContext, useDraft } from '../../session/context'
import { ApprovalSheet, Button, ErrorNotice, Loading, Panel, StatusWord, TextArea } from '../../ui'
import { phrase, useWrite, type Word } from '../operator/paired'
import { Raw, WriteError } from '../operator/parts'
import { routeScope } from '../operator/route'
import { unfinishedWorkflow, useWorkflows, workflowKey } from './useWorkflows'

type Props = {
  project: string; nativeRun: string; revision: string; definition: WorkflowDefinition; verification?: string
  operator?: OperatorSession
  /** The digest of the native approval on screen, for workflows recorded before previews existed. */
  confirmation?: string
  /** Read again after every step. */
  changed?: QueryKey
  /** Called after a step whose answer arrived. */
  onAdvance?: () => void
}

const WORDS: Record<WorkflowStatus, Word> = {
  ready: { word: 'Ready to continue', tone: 'none' }, running: { word: 'Running or interrupted', tone: 'warn' }, paused: { word: 'Paused', tone: 'none' },
  complete: { word: 'Finished', tone: 'none' }, cancelled: { word: 'Cancelled', tone: 'none' },
  recovery_required: { word: 'Needs recovery', tone: 'warn' }, unavailable: { word: 'Unavailable', tone: 'warn' },
}
const word = (status: string): Word => (WORDS as Record<string, Word>)[status] ?? { word: phrase(status), tone: 'none' }

/** A journaled workflow over one investigation or verification session. Nothing advances by itself. */
export function WorkflowPanel(props: Props) {
  const shared = useContext(SessionContext)
  const session = props.operator ?? (shared?.state.status === 'paired' && shared.state.session.project === props.project ? shared.state.session : null)
  return <Panel title="Workflow" level={3}>
    {session ? <Workflows {...props} operator={session} />
      : shared?.state.status === 'disabled' ? <p className="muted">Workflows need a paired browser, and pairing is turned off on this server.</p>
      : <div className="row"><p>Workflows need this browser to be paired with the project.</p><Button onClick={() => shared?.openPairing()}>Pair this browser</Button></div>}
  </Panel>
}

function Workflows({ project, nativeRun, revision, definition, verification, operator, confirmation, changed, onAdvance }: Props & { operator: OperatorSession }) {
  const list = useWorkflows(project, nativeRun, verification ?? null)
  const refresh = [workflowKey(project), ...(changed ? [changed] : [])]
  const [chosen, setChosen] = useState<string | null>(null)
  if (list.error && !list.data) {
    if (list.error instanceof ApiError && list.error.code === 'RUNTIME_DISABLED') return <p className="muted">Workflows are turned off on this server. The setting is <code>BUILDLENS_RUNTIME_ENABLED</code>.</p>
    return <ErrorNotice error={list.error} onRetry={() => void list.refetch()} />
  }
  if (!list.data) return <Loading>Loading workflows…</Loading>
  const item = list.data.find(entry => entry.id === chosen) ?? list.data.find(unfinishedWorkflow)
  const others = list.data.filter(entry => entry !== item)
  return <div className="stack">
    {item ? <OneWorkflow key={item.id + item.generation} item={item} operator={operator} confirmation={confirmation} refresh={refresh} onAdvance={onAdvance} />
      : <Start {...{ definition, nativeRun, revision, verification, operator, refresh, onAdvance }} onStarted={setChosen} />}
    {others.length ? <details><summary>Other workflows ({others.length})</summary><ul className="choice-list">{others.map(entry =>
      <li key={entry.id}><button type="button" className="choice" onClick={() => setChosen(entry.id)}><strong>{entry.id.slice(0, 8)}</strong><span className="muted">{word(entry.status).word}</span></button></li>)}</ul></details> : null}
  </div>
}

function Start({ definition, nativeRun, revision, verification, operator, refresh, onStarted, onAdvance }: {
  definition: WorkflowDefinition; nativeRun: string; revision: string; verification?: string; operator: OperatorSession
  refresh: QueryKey[]; onStarted: (id: string) => void; onAdvance?: () => void
}) {
  const [repair, setRepair] = useState(false)
  const [episode, setEpisode] = useDraft(`workflow-episode/${nativeRun}`)
  const [problem, setProblem] = useState('')
  const start = useWrite((spec: Record<string, unknown>) => createWorkflow(operator, spec), { changed: refresh, onSuccess: value => { onStarted(value.id); onAdvance?.() } })
  function submit() {
    setProblem('')
    let exploration: unknown
    if (episode.trim()) {
      try { exploration = JSON.parse(episode) } catch { setProblem('The episode is not valid JSON.'); return }
    }
    start.mutate({
      definition, native_run: nativeRun, revision, verification: verification ?? null,
      ...(exploration ? { exploration } : {}), ...(repair ? { repair: { max_rounds: 2, paths: [], diagnostic_jobs: [] } } : {}),
    })
  }
  return <>
    <p className="muted">Records every step, so work continues after an interruption. You still start each step and approve each decision.</p>
    {definition === 'verification_repair' ? <label className="check"><input type="checkbox" checked={repair} onChange={event => setRepair(event.target.checked)} />
      Allow up to two repair rounds inside the existing grant. Each one asks for its own approval.</label>
      : <details><summary>Bind a runtime episode</summary><TextArea label="Episode (JSON)" evidence rows={5} maxLength={65536} value={episode} error={problem || undefined}
        onChange={event => setEpisode(event.target.value)} hint="A Build, its checkpoint, an environment and one exploration job. Running it needs a separate approval." /></details>}
    <WriteError error={start.error} title="The workflow was not created." />
    <Button className="align-start" busy={start.isPending} onClick={submit}>Start a workflow</Button>
  </>
}

function OneWorkflow({ item, operator, confirmation, refresh, onAdvance }: { item: Workflow; operator: OperatorSession; confirmation?: string; refresh: QueryKey[]; onAdvance?: () => void }) {
  const { project } = operator
  const [review, setReview] = useDraft(`workflow-review/${item.id}`)
  const [open, setOpen] = useState(false)
  const waiting = Boolean(item.pending_ref)
  const read = useQuery({ queryKey: workflowKey(project, item.id, 'decision', item.generation), enabled: waiting, queryFn: ({ signal }) => getWorkflowDecision(project, item.id, signal) })
  const step = useWrite((action: 'advance' | 'recover' | 'cancel') => stepWorkflow(operator, item, action), { changed: refresh, onSuccess: onAdvance })
  const revise = useWrite((text: string) => reviewWorkflowDecision(operator, item, text), { changed: [] })
  const decide = useWrite((decision: Pick<WorkflowDecision, 'confirmation' | 'review'>) => decideWorkflow(operator, item, decision), { changed: refresh, onSuccess: () => { setOpen(false); onAdvance?.() } })
  // runtime.v1 workflows have no preview of their own: the native approval on screen names the digest.
  const legacy = item.version !== 'runtime.v2' && !read.data && confirmation ? { kind: 'native approval', body: null, confirmation, review_required: false, review: '' } : null
  const decision = revise.data ?? read.data ?? legacy
  const missing = decision?.review_required && (review.trim().length < 20 || decision.review !== review)
  const { word: status, tone } = word(item.status)
  return <>
    <p><StatusWord tone={tone}>{status}</StatusWord> <span className="muted">{phrase(item.phase)}, step {item.generation}</span></p>
    <WriteError error={step.error ?? (open ? null : decide.error)} title="The step was refused." />
    {waiting ? <>
      {read.error && !decision ? <ErrorNotice error={read.error} title="The pending decision could not be read." onRetry={() => void read.refetch()} /> : !decision ? <Loading>Loading the pending decision…</Loading> : null}
      {decision?.review_required ? <><TextArea label="Impact review of the repaired files" rows={3} minLength={20} maxLength={4000} value={review} onChange={event => setReview(event.target.value)}
        hint="At least 20 characters. The approval covers this exact text." />
        {decision.review !== review ? <Button className="align-start" disabled={review.trim().length < 20} busy={revise.isPending} onClick={() => revise.mutate(review)}>Update the decision</Button> : null}</> : null}
      <WriteError error={revise.error} />
    </> : null}
    <div className="step-actions">
      {waiting ? <Button variant="primary" disabled={!decision || Boolean(missing)} onClick={() => setOpen(true)}>Review the decision</Button> : null}
      {['ready', 'paused'].includes(item.status) && !waiting ? <Button variant="primary" busy={step.isPending} onClick={() => step.mutate('advance')}>Run the next step</Button> : null}
      {['running', 'recovery_required'].includes(item.status) ? <Button busy={step.isPending} onClick={() => step.mutate('recover')}>Reconcile and recover</Button> : null}
      {unfinishedWorkflow(item) ? <Button variant="quiet" disabled={step.isPending} onClick={() => step.mutate('cancel')}>Cancel the workflow</Button> : null}
    </div>
    <Events project={project} item={item} />
    <ApprovalSheet request={open && decision ? decisionRequest(item, decision) : null} approveLabel="Approve and continue" busy={decide.isPending} error={decide.error}
      onClose={() => { setOpen(false); decide.reset() }} onApprove={digest => decide.mutate({ confirmation: digest, review: decision?.review ?? '' })} />
  </>
}

const DECISIONS: Record<string, { title: string; effect: string }> = {
  investigation_approve: { title: 'Approve this model request', effect: 'Sends exactly the content below to the model provider, once, and continues the workflow.' },
  verification_approve: { title: 'Approve these checks', effect: 'Runs exactly the checks below in the sandbox and continues the workflow.' },
}
function decisionRequest(item: Workflow, decision: WorkflowDecision) {
  const known = DECISIONS[decision.kind] ?? { title: 'Approve this decision', effect: `Continues the workflow with this decision: ${phrase(decision.kind).toLowerCase()}.` }
  const route = typeof decision.body === 'object' && decision.body !== null && 'route' in decision.body ? decision.body.route : null
  return {
    title: known.title, digest: decision.confirmation, effect: <p>{known.effect}</p>,
    scope: [{ label: 'Workflow', value: <code>{item.id}</code> }, { label: 'Decision', value: phrase(decision.kind) }, ...routeScope(route),
      ...(decision.review ? [{ label: 'Your review', value: decision.review }] : []),
      { label: 'Exact content', value: decision.body === null ? 'Shown on the page behind this sheet' : <Raw label="Show the content" value={decision.body} /> }],
    notProven: ['That the next step will succeed. Later decisions need their own approval.'],
  }
}

function Events({ project, item }: { project: string; item: Workflow }) {
  const [open, setOpen] = useState(false)
  const query = useQuery({ queryKey: workflowKey(project, item.id, 'events', item.cursor), enabled: open, queryFn: ({ signal }) => getWorkflowEvents(project, item.id, signal) })
  return <details onToggle={event => setOpen(event.currentTarget.open)}><summary>Recorded events</summary>
    {query.error ? <ErrorNotice error={query.error} onRetry={() => void query.refetch()} /> : !query.data ? <Loading>Loading events…</Loading>
      : query.data.length ? <pre tabIndex={0} role="region" aria-label="Recorded events">{query.data.map(event => `${event.cursor}  ${JSON.stringify(event.payload)}`).join('\n')}</pre> : <p className="muted">No events yet.</p>}
  </details>
}
