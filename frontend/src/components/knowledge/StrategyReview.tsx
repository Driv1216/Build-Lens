import { useContext, useState } from 'react'
import { operatorRequest } from '../../api/build'
import type { Retained } from '../../api/planning'
import { SessionContext } from '../../session/context'

type Review = {
  recorded_exceptions: Record<string,string>; binding_current?: boolean; strategy: string; review: string; generation: number; current: string | null
  blockers: Record<string, { code?: string; text?: string; reason?: string; task?: string }>
  warnings: unknown[]; invalid: string[]; coverage: string
}

export function StrategyReview({ project, plan, retained }: { project: string; plan: string; retained: Retained }) {
  const [report, setReport] = useState<Review>()
  const [reasons, setReasons] = useState<Record<string, string>>({})
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const { revision } = retained
  const shared = useContext(SessionContext)
  const session = shared?.state.status === 'paired' && shared.state.session.project === project ? shared.state.session : null
  async function review(strategy: string, approve = false) {
    if (!session) return
    setBusy(true)
    setMessage('')
    try {
      const base = 'plans/' + plan + '/revisions/' + revision.id + '/'
      if (approve && report) {
        await operatorRequest(session, base + 'approve', { strategy, decision: { review: report.review, exceptions: reasons } })
        setMessage('Approved strategy ' + strategy + '. Build still requires a separate grant.')
      }
      setReasons({})
      setReport(await operatorRequest<Review>(session, base + 'review', { strategy }))
    } catch (error) { setReport(undefined); setMessage(String(error)) }
    finally { setBusy(false) }
  }
  if (revision.contract !== 'plan.v2') return <p>Legacy revision · {retained.approval === 'approved' ? 'Existing approval retained.' : 'Revise and publish to request strategy approval.'}</p>
  return <section className="card">
    <h3>Strategy approval</h3>
    <p>Review each alternative separately. {session ? null : shared?.state.status === 'disabled' ? 'Approval needs a paired browser, and pairing is turned off on this server.' : <button type="button" onClick={() => shared?.openPairing()}>Pair this browser to approve</button>}</p>
    {revision.draft.strategies.map(s => <button type="button" key={s.id} disabled={busy || !session || retained.freshness !== 'current'}
      onClick={() => void review(s.id)}>Review {s.title}</button>)}
    {message && <p role="status">{message}</p>}
    {report && <section>
      <h4>{report.strategy} · {report.current ? (report.binding_current ? 'Approved generation ' : 'Stale generation ') + report.generation : 'Awaiting approval'}</h4>
      <p>Coverage includes {report.coverage}. Check the remaining prose for unstated dependencies.</p>
      {report.invalid.map(issue => <p className="error" key={issue}>{issue}</p>)}
      {Object.entries(report.blockers).map(([key, item]) => <label key={key}>
        Material dependency · {item.text || item.code} {item.reason || item.task}
        {report.recorded_exceptions[key] && <span>Recorded exception · {report.recorded_exceptions[key]}</span>}
        {!report.binding_current && <textarea aria-label={'Owner exception for ' + (item.text || item.code)} placeholder="Record why this unresolved dependency can be accepted" value={reasons[key] ?? ''}
          onChange={e => setReasons({ ...reasons, [key]: e.target.value })} />}
      </label>)}
      <details><summary>{report.warnings.length} non-blocking qualifications</summary>
        {report.warnings.map((w,i) => <p key={i}>{typeof w === 'string' ? w : JSON.stringify(w)}</p>)}
      </details>
      {!report.binding_current && <button type="button" disabled={busy || !!report.invalid.length || Object.keys(report.blockers).some(k => !reasons[k]?.trim())}
        onClick={() => void review(report.strategy, true)}>Approve {report.strategy}{Object.keys(report.blockers).length ? ' with recorded exceptions' : ''}</button>}
    </section>}
  </section>
}
