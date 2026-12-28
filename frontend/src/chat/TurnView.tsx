import { useState, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router'
import type { AskResponse } from '../api/ask'
import type { Mode, Options, Turn } from '../api/chats'
import { ApiError } from '../api/http'
import { interpretImpact, loadImpact, type ImpactInput, type ImpactReport } from '../api/impact'
import { keys } from '../api/keys'
import { getPlan } from '../api/planning'
import { pinned } from '../api/query'
import { RunView } from '../components/build/RunView'
import { AskError, Replaceable } from '../components/AskPage'
import { ReadView } from '../components/evidence/ReadView'
import { useLink } from '../components/evidence/useLink'
import { visible } from '../components/evidence/visible'
import { EntityForm } from '../components/impact/ChangeForms'
import { operationText } from '../components/impact/operations'
import { ReportView } from '../components/impact/ReportView'
import '../components/impact/impact.css'
import { Run } from '../components/investigate/Run'
import '../components/investigate/investigate.css'
import '../components/plan/plan.css'
import { planKey } from '../components/plan/planKeys'
import { PublishedPlan } from '../components/plan/PublishedPlan'
import { WorkingPlan } from '../components/plan/WorkingPlan'
import { CreateReview, ReviewDetail } from '../components/reviews/ReviewsPage'
import '../components/ask/ask.css'
import { useProject } from '../project/context'
import type { PageId } from '../routes'
import { SessionGate } from '../session/SessionGate'
import { Icon } from '../shell/icons'
import { Button, ErrorNotice, Loading, Menu } from '../ui'
import { useChatActions } from './context'
import { ACTIONS, actionForKind, actionOf, choose, isPatch, mentioned, patchOf } from './route'
import { declared, looseReportKey, reportFor, reportKey } from './work'

const WORKING: Record<Turn['kind'], string> = {
  ask: 'Finding evidence and writing an answer…', investigation: 'Starting the investigation…', impact: 'Following what depends on it…',
  plan: 'Collecting evidence for a plan…', build: 'Opening the Build…', review: 'Preparing the review…',
}
const PAGE: Partial<Record<Turn['kind'], { page: PageId; query: string }>> = {
  investigation: { page: 'investigate', query: 'run' }, plan: { page: 'plan', query: 'plan' }, impact: { page: 'impact', query: 'report' }, build: { page: 'build', query: 'run' },
}

/** One message and the work it started. */
export function TurnView({ chat, turn }: { chat: string; turn: Turn }) {
  const { work, start } = useChatActions()
  const now = work.get(turn.id)
  const files = turn.detail && 'snapshot' in turn.detail ? turn.detail.locators : []
  return <section id={`turn-${turn.id}`} className="turn-item" aria-label={visible(turn.message).slice(0, 80)}>
    <div className="bubble"><p>{visible(turn.message)}</p>{files.length ? <p className="bubble-files">{files.map(path => <span key={path}><Icon name="file" size={13} />{path}</span>)}</p> : null}</div>
    <Chosen chat={chat} turn={turn} />
    <div className="reply">
      {now?.state === 'working' ? <p role="status" className="loading"><span className="spinner" />{WORKING[turn.kind]}</p>
        : now?.state === 'failed' ? <>{turn.kind === 'ask' ? <AskError error={now.error} /> : <ErrorNotice error={now.error} title="This did not start." />}<div className="row"><Button onClick={() => start(chat, turn)}>Try again</Button></div></>
          : <Reply chat={chat} turn={turn} />}
    </div>
  </section>
}

/** What was started, why, and the way to do something else with the same message. */
function Chosen({ chat, turn }: { chat: string; turn: Turn }) {
  const { send } = useChatActions()
  const link = useLink()
  const action = actionForKind(turn.kind)
  // The rules are fixed, so the reason can be worked out again. A question that ran without a model has its own.
  const reason = [true, false].map(can => choose(turn.message, can)).find(item => actionOf(item.mode).kind === turn.kind)?.why
  const made = turn.mode === 'auto' && turn.record !== null && turn.detail === null
  const page = turn.record ? PAGE[turn.kind] : undefined
  const choices = ACTIONS.filter(item => item.id !== 'auto' && item.id !== action.id)
  return <div className="chosen"><Icon name={action.icon} size={15} /><p><strong>{action.label}</strong>
    {turn.mode === 'auto' && !made && reason ? <span className="chosen-why"> Chosen because {reason}.</span> : null}
    {turn.mode === 'build' ? <span className="chosen-why"> A Build starts from a plan you approve.</span> : null}</p>
    {page ? <Link to={link(page.page, { [page.query]: turn.record })}>Open as a page</Link> : null}
    {made ? null : <Menu label="Do something else with this message" align="right" className="icon-button" choices={choices}
      onChoose={id => send(chat, { text: turn.message, mode: id as Mode, files: turn.detail && 'snapshot' in turn.detail ? turn.detail.locators : [], profile: 'local' })}><Icon name="dots" /></Menu>}
  </div>
}

function Reply({ chat, turn }: { chat: string; turn: Turn }) {
  const { settle } = useChatActions()
  const { record } = turn
  const keep = (value: string) => settle(chat, turn.id, value)
  if (turn.kind === 'ask') return turn.detail && 'answer' in turn.detail ? <Replaceable result={turn.detail as AskResponse} /> : <NotStarted chat={chat} turn={turn} text="This question has no answer yet." />
  if (turn.kind === 'review') return <SessionGate>{session => record ? <ReviewDetail session={session} id={record} />
    : <ReviewStart message={turn.message}>{fields => <CreateReview session={session} start={fields} onCreated={run => keep(run.id)} />}</ReviewStart>}</SessionGate>
  if (turn.kind === 'impact') return record ? <SavedReport id={record} /> : <ImpactStart turn={turn} onReport={keep} />
  if (!record) return <NotStarted chat={chat} turn={turn} text="This was not started." />
  if (turn.kind === 'investigation') return <Run id={record} />
  if (turn.kind === 'plan') return <Plan plan={record} />
  return <SessionGate>{session => <RunView session={session} run={record} />}</SessionGate>
}

function NotStarted({ chat, turn, text }: { chat: string; turn: Turn; text: string }) {
  const { start } = useChatActions()
  const { snapshotId } = useProject()
  return <div className="row"><p className="muted">{text}</p><Button disabled={!snapshotId} onClick={() => start(chat, turn)}>{turn.kind === 'ask' ? 'Ask again' : 'Start it'}</Button></div>
}

/** The working draft, or the published revision once there is one. */
function Plan({ plan }: { plan: string }) {
  const { projectId } = useProject()
  const [chosen, setChosen] = useState<string | null>(null)
  const query = useQuery({ queryKey: planKey(projectId, plan, 'draft'), queryFn: ({ signal }) => getPlan(projectId, plan, signal) })
  const revision = chosen ?? (query.data?.status === 'published' ? query.data.parent : null) ?? ''
  return <ReadView query={query} loading="Opening the plan…" errorTitle="The plan could not be opened.">{() => revision
    ? <PublishedPlan key={revision} plan={plan} revision={revision} onRevision={value => setChosen(value ?? '')} />
    : <WorkingPlan plan={plan} onRevision={value => setChosen(value ?? '')} />}</ReadView>
}

function SavedReport({ id }: { id: string }) {
  const { projectId } = useProject()
  const query = useQuery({ queryKey: reportKey(projectId, id), ...pinned, queryFn: ({ signal }) => loadImpact(projectId, id, signal) })
  return <ReadView query={query} loading="Opening the report…" errorTitle="The report could not be opened.">{report => <ReportView report={report} saved />}</ReadView>
}

/** The message did not name exactly one thing, so the person points at it. */
function ImpactStart({ turn, onReport }: { turn: Turn; onReport: (id: string) => void }) {
  const { projectId, project, snapshotId } = useProject()
  const options = turn.detail && 'snapshot' in turn.detail ? turn.detail : { snapshot: snapshotId, ...mentioned(turn.message, project?.root_path) } satisfies Omit<Options, 'profile'>
  const before = { snapshot_id: options.snapshot }
  const [search, setSearch] = useState(false)
  const reading = useQuery({ queryKey: keys.analysis(projectId, options.snapshot, 'chat-reading', turn.id), enabled: !isPatch(turn.message), retry: false,
    queryFn: ({ signal }) => interpretImpact(projectId, before, turn.message.slice(0, 2048), signal).catch(() => ({ candidate: null, targets: [], unknowns: [] })) })
  const parts = useQuery({ queryKey: keys.analysis(projectId, options.snapshot, 'chat-parts', turn.id), retry: false, queryFn: ({ signal }) => declared(projectId, options.snapshot, options, signal) })
  const client = useQueryClient()
  const loose = useQuery<ImpactReport>({ queryKey: looseReportKey(projectId, turn.id), enabled: false })
  const run = useMutation({ mutationFn: (input: ImpactInput) => reportFor(client, projectId, turn.id, input), onSuccess: ({ record }) => { if (record) onReport(record) } })
  const patch = isPatch(turn.message)
  const analysePatch = () => run.mutate({ mode: 'patch', before, patch: patchOf(turn.message) })
  const choose = (entity: string) => run.mutate({ mode: 'entity', before, entity })
  if (run.isPending || (!patch && reading.isPending) || parts.isPending) return <Loading>Finding what the message describes…</Loading>
  if (loose.data) return <><div className="notice"><p>The analysis used all its time, so there was none left to store it. This result is gone after a reload.</p></div><ReportView report={loose.data} saved={false} /></>
  const { candidate = null, targets = [] } = reading.data ?? {}
  return <div className="stack">
    {run.error ? <ErrorNotice error={run.error} title={run.error instanceof ApiError && run.error.code === 'IMPACT_PREPARATION_REQUIRED' ? 'This file has not been prepared for this kind of analysis.' : 'The analysis could not run.'} action={<PreparePage />} /> : null}
    {patch ? <div className="row"><p className="muted">This patch has not been analysed.</p><Button onClick={analysePatch}>Analyse it</Button></div> : null}
    {candidate ? <><p>Read as <strong>{visible(operationText(candidate))}</strong>. Nothing in your files changes.</p>
      {targets.length ? <div className="row">{targets.slice(0, 6).map(item => <Button key={item.key} onClick={() => run.mutate({ mode: 'hypothesis', before, locators: [item.locator], operations: [candidate], confirm: true })}>Analyse it in <code>{visible(item.locator)}</code></Button>)}</div>
        : <p className="muted">The place it names was not found in this snapshot.</p>}</> : null}
    {!candidate && !patch ? <>
      <p>{parts.data?.length ? 'Which part of the code would change?' : 'Which part of the code would change? The message names none that is in this snapshot.'}</p>
      {parts.data?.length ? <ul className="answer-choices">{parts.data.slice(0, 8).map(item => <li key={item.entity_key}><button type="button" onClick={() => choose(item.entity_key)}><strong>{visible(item.qualified_name ?? item.name)}</strong><span className="muted">{visible(item.locator)}</span></button></li>)}</ul> : null}
      {search || !parts.data?.length ? <EntityForm entity="" onChoose={choose} /> : <div className="row"><Button variant="quiet" onClick={() => setSearch(true)}>Something else</Button></div>}</> : null}
  </div>
}

function PreparePage() {
  const link = useLink()
  return <Link to={link('impact')}>Open Check impact</Link>
}

/** Reviews compare two states. The two newest snapshots are the usual answer. */
function ReviewStart({ message, children }: { message: string; children: (fields: Record<string, string>) => ReactNode }) {
  const { snapshot, snapshotId } = useProject()
  const [fields] = useState((): Record<string, string> => isPatch(message) ? { base: snapshotId, patch: patchOf(message) } as Record<string, string> : { head: snapshotId, base: snapshot?.predecessor_id ?? '' })
  return children(fields)
}
