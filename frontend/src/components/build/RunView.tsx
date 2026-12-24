import type { ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router'
import type { OperatorSession, RunView as View, VerificationSummary } from '../../api/build'
import { AsyncView, StatusWord, Tabs, type Tone } from '../../ui'
import { phrase, plural, when } from '../operator/paired'
import { ApplicationTab } from './Application'
import { Coding } from './Coding'
import { History } from './History'
import { NextStep } from './NextStep'
import { Scope } from './Scope'
import { useRun, useVerifications } from './useRun'
import { Verification } from './Verification'
import { reportWord, runWord, scopeText, sessionWord } from './words'
import '../../project/project.css'

export function RunView({ session, run }: { session: OperatorSession; run: string }) {
  const query = useRun(session, run)
  return <AsyncView query={query} loading="Loading the Build…" errorTitle="This Build could not be opened.">
    {view => <Loaded session={session} view={view} />}
  </AsyncView>
}

function Loaded({ session, view }: { session: OperatorSession; view: View }) {
  const { state } = view
  const sessions = useVerifications(session, state.grant.run)
  const latest = sessions.data?.find(item => item.checkpoint === state.checkpoint)
  return <>
    <NextStep session={session} view={view} latest={latest} />
    <Progress view={view} latest={latest} loaded={sessions.data !== undefined} />
    <Tabs label="Build record" tabs={[
      { id: 'scope', label: 'Scope', content: () => <Scope session={session} view={view} /> },
      { id: 'coding', label: 'Coding', content: () => <Coding session={session} view={view} /> },
      { id: 'verification', label: 'Verification', content: () => <Verification session={session} view={view} sessions={sessions} /> },
      { id: 'application', label: 'Application', content: () => <ApplicationTab session={session} view={view} sessions={sessions} /> },
      { id: 'history', label: 'History', content: () => <History session={session} view={view} /> },
    ]} />
  </>
}

/** Where the Build stands, in the order things happen. */
function Progress({ view, latest, loaded }: { view: View; latest: VerificationSummary | undefined; loaded: boolean }) {
  const { state } = view
  const { grant } = state
  const done = state.tasks.filter(task => task.status === 'implemented').length
  const waiting = state.status === 'approval_required'
  const verdict = latest?.report_status ? reportWord(latest.report_status) : latest ? sessionWord(latest.status) : null
  return <ol className="ledger" aria-label="Progress of this Build">
    <Row label="Grant" tone={waiting ? 'warn' : 'none'} word={waiting ? 'Not approved' : 'Approved'} tab={null} link="Open scope">
      May change {scopeText(grant.scope)} with the {grant.budget.profile} budget.</Row>
    <Row label="Implementation" tone="none" word={done === state.tasks.length ? 'Done' : waiting ? 'Waiting' : runWord(state.status).word} tab="coding" link="Open coding">
      {done} of {plural(state.tasks.length, 'task')} implemented{state.agent?.stop_reason ? `. The agent stopped: ${phrase(state.agent.stop_reason).toLowerCase()}` : ''}.</Row>
    <Row label="Verification" tone={verdict?.tone ?? 'none'} word={verdict?.word ?? (loaded ? 'Not started' : 'Loading…')} tab="verification" link="Open verification">
      {latest ? `Session of ${when(latest.created_at)}, for the current candidate.` : 'No session covers the current candidate.'}</Row>
    <Row label="Checkout" tone="none" word={state.application ? 'Applied' : 'Unchanged'} tab="application" link="Open application">
      {state.application ? 'The candidate was applied to your checkout.' : 'This Build has not been applied to your checkout.'}</Row>
  </ol>
}

function Row({ label, tone, word, tab, link, children }: { label: string; tone: Tone; word: string; tab: string | null; link: string; children: ReactNode }) {
  const [params] = useSearchParams()
  const next = new URLSearchParams(params)
  if (tab) next.set('tab', tab)
  else next.delete('tab')
  return <li className={`margin-row ledger-row ledger-${tone}`} aria-label={label}>
    <div className="margin"><StatusWord tone={tone}>{word}</StatusWord></div>
    <div className="ledger-body"><div><strong>{label}</strong> <span className="muted">{children}</span></div>
      <div className="row"><Link to={`?${next}`}>{link}</Link></div></div>
  </li>
}
