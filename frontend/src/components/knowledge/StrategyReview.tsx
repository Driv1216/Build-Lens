import { useContext, useState, type FormEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import type { OperatorSession } from '../../api/build'
import { http } from '../../api/http'
import { keys } from '../../api/keys'
import type { Retained, Strategy } from '../../api/planning'
import { SessionContext } from '../../session/context'
import { ApprovalSheet, Button, ErrorNotice, Loading, Panel, StatusWord, TextArea } from '../../ui'
import { phrase, plural, useWrite, type Word } from '../operator/paired'
import { isApproved, reviewKey, reviewPath, strategyReport, type Dependency, type StrategyReport } from './approvals'
import '../operator/paired.css'

type Props = { project: string; plan: string; retained: Retained }

/** Approves one strategy of one published revision. A Build needs its own write grant after this. */
export function StrategyReview(props: Props) {
  const shared = useContext(SessionContext)
  const { project, retained } = props
  const session = shared?.state.status === 'paired' && shared.state.session.project === project ? shared.state.session : null
  if (retained.revision.contract !== 'plan.v2') return <Panel title="Strategy approval">
    <p className="muted">{retained.approval === 'approved' ? 'This older revision was approved as a whole. The approval still counts.' : 'This older revision cannot be approved. Revise and publish the plan first.'}</p></Panel>
  return <Panel title="Strategy approval">
    {retained.freshness !== 'current' ? <p className="muted">The code this plan was made for has changed. Revise the plan before approving a strategy.</p>
      : session ? <ul className="plain-list stack">{retained.revision.draft.strategies.map(item => <li key={item.id}><Approval {...props} session={session} strategy={item} /></li>)}</ul>
      : shared?.state.status === 'disabled' ? <p className="muted">Approval needs a paired browser, and pairing is turned off on this server.</p>
      : <div className="row"><p>Approval needs this browser to be paired with the project.</p><Button onClick={() => shared?.openPairing()}>Pair this browser</Button></div>}
  </Panel>
}

function standing(report: StrategyReport): Word {
  if (isApproved(report)) return { word: 'Approved', tone: 'ok' }
  if (report.current) return { word: 'Approval out of date', tone: 'warn' }
  return report.invalid.length ? { word: 'Cannot be approved', tone: 'fail' } : { word: 'Not approved', tone: 'none' }
}
const wording = (item: Dependency) => item.text || (item.code ? phrase(item.code) : 'Unnamed dependency')

function Approval({ project, plan, retained, session, strategy }: Props & { session: OperatorSession; strategy: Strategy }) {
  const revision = retained.revision.id
  const query = useQuery(strategyReport(session, plan, revision, strategy.id))
  const [reasons, setReasons] = useState<Record<string, string>>({})
  const [asked, setAsked] = useState<string | null>(null)
  const report = query.data
  const approve = useWrite(({ review, exceptions }: { review: string; exceptions: Record<string, string> }) =>
    http.post(`${reviewPath(project, plan, revision)}/approve`, { strategy: strategy.id, decision: { review, exceptions } }, { csrf: session.csrf }),
  { changed: [reviewKey(project, plan, revision), keys.plans(project)], onSuccess: () => { setAsked(null); setReasons({}) } })
  if (!report) return query.error ? <ErrorNotice error={query.error} title={`The approval of "${strategy.title}" could not be read.`} onRetry={() => void query.refetch()} /> : <Loading>Reading the approval of {strategy.title}…</Loading>
  const { word, tone } = standing(report)
  const open = Object.entries(report.blockers)
  const approved = isApproved(report)
  const exceptions = Object.fromEntries(open.map(([key]) => [key, reasons[key]?.trim() ?? '']))
  function submit(event: FormEvent) { event.preventDefault(); approve.reset(); setAsked(report!.review) }
  return <form className="form" onSubmit={submit}>
    <div className="row"><strong>{strategy.title}</strong><StatusWord tone={tone}>{word}</StatusWord></div>
    {report.invalid.length ? <p>The plan refers to something that is missing: {report.invalid.map(item => phrase(item).toLowerCase()).join(', ')}. Revise it.</p> : null}
    {open.length ? <><p className="muted">{plural(open.length, 'thing')} this strategy relies on {open.length === 1 ? 'is' : 'are'} not established{approved ? '. Accepted with the reasons below.' : '. Say why each can be accepted.'}</p>
      {open.map(([key, item]) => approved ? <p key={key}>{wording(item)}: <span className="muted">{report.recorded_exceptions[key] ?? 'no reason recorded'}</span></p>
        : <TextArea key={key} label={wording(item)} hint={item.status ? `Now: ${phrase(item.status).toLowerCase()}.` : item.reason} required maxLength={1000} rows={2} value={reasons[key] ?? ''}
          onChange={event => setReasons(current => ({ ...current, [key]: event.target.value }))} />)}</> : null}
    {report.warnings.length ? <details><summary>{plural(report.warnings.length, 'other limit')} of this plan</summary>
      <ul>{report.warnings.map((item, index) => <li key={index}>{typeof item === 'string' ? item : wording(item as Dependency)}</li>)}</ul></details> : null}
    {approved || report.invalid.length ? null : <Button type="submit">Review for approval</Button>}
    <ApprovalSheet request={asked ? {
      title: 'Approve this strategy', digest: report.review, effect: <p>Lets a Build be prepared from this strategy. It allows no edit: the Build asks for its own write grant.</p>,
      scope: [{ label: 'Strategy', value: strategy.title }, { label: 'Changes', value: strategy.changes.length ? <ul>{strategy.changes.map(item => <li key={item.id}>{item.description}</li>)}</ul> : 'None listed' },
        { label: 'Accepted as unproven', value: open.length ? <ul>{open.map(([key, item]) => <li key={key}>{wording(item)}: {exceptions[key]}</li>)}</ul> : 'Nothing' }],
      notProven: [...open.map(([, item]) => wording(item)), `Anything outside ${report.coverage}. Read the plan for dependencies it only mentions in its text.`],
    } : null} approveLabel="Approve this strategy" busy={approve.isPending} error={approve.error} onClose={() => setAsked(null)} onApprove={review => approve.mutate({ review, exceptions })} />
  </form>
}
