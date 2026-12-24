import { useState, type ReactNode } from 'react'
import { useNavigate, useSearchParams } from 'react-router'
import type { NextAction, OperatorSession, RunView, VerificationSummary } from '../../api/build'
import { pageHref } from '../../routes'
import { useSession } from '../../session/context'
import { ApprovalSheet, Button, Dialog, ErrorNotice, Loading } from '../../ui'
import { WriteError } from '../operator/parts'
import { BudgetDialog } from './Budget'
import { grantRequest, outboundRequest } from './requests'
import { planChangesDraft, useNextActions, useRunStep } from './useRun'

const TITLES: Record<string, string> = {
  approve: 'Next: approve the write grant.', recover_edit: 'Next: recover the interrupted edit.', recover_diagnostic: 'Next: recover the interrupted diagnostic.',
  verify: 'Next: verify the candidate.', recover_agent: 'Next: recover the interrupted coding round.', resume_agent: 'Next: resume the coding agent.',
  extend_budget: 'Next: raise the budget.', amend_plan: 'Next: revise the plan.', approve_outbound: 'Next: review the model request.',
  advance_agent: 'Next: review the proposed action.', preview_agent: 'Next: prepare a model request.',
}
/** Steps that only need the exact state they were shown with. */
const DIRECT: Record<string, { label: string; confirm: boolean }> = {
  recover_edit: { label: 'Recover the edit', confirm: true }, recover_diagnostic: { label: 'Recover the diagnostic', confirm: true },
  recover_agent: { label: 'Recover the coding round', confirm: true }, resume_agent: { label: 'Resume the agent', confirm: true },
  preview_agent: { label: 'Prepare the request', confirm: false }, replace_outbound: { label: 'Prepare another request', confirm: false },
}

/** The one step worth taking now, from the server's own list of legal steps. */
export function NextStep({ session, view, latest }: { session: OperatorSession; view: RunView; latest: VerificationSummary | undefined }) {
  const { state } = view
  const next = useNextActions(session, state.grant.run)
  const step = useRunStep(session, view)
  const [sheet, setSheet] = useState<'approve' | 'outbound' | 'cancel' | 'budget' | null>(null)
  const [params, setParams] = useSearchParams()
  const { drafts } = useSession()
  const navigate = useNavigate()
  const close = () => { setSheet(null); step.reset() }
  const open = (tab: string) => { const value = new URLSearchParams(params); value.set('tab', tab); setParams(value) }
  const has = (action: string) => next.data?.actions.some(item => item.action === action) ?? false
  const run = (item: NextAction) => step.mutate({ path: item.path, details: {
    ...(DIRECT[item.action].confirm ? { confirmation: view.digest } : {}), ...(item.path === 'agent/preview' ? { paths: [] } : {}),
  } })
  // An older answer belongs to a state that is no longer on screen.
  const current = next.data?.generation === state.generation ? next.data.actions : null
  const first = current?.find(item => !['cancel', 'rollback', 'edit', 'collect_workspace', 'replace_outbound'].includes(item.action))

  let title = first ? TITLES[first.action] ?? `Next: ${first.action.replaceAll('_', ' ')}.` : ''
  let reason: ReactNode = first?.reason
  let control: ReactNode = null
  if (state.status === 'applied') { title = 'This Build is applied to your checkout.'; reason = 'Commit or change it like any other edit. BuildLens does not commit for you.' }
  else if (state.status === 'cancelled') { title = 'This Build was cancelled.'; reason = first?.reason ?? 'Its record is kept. Start another from the plan.' }
  if (first?.action === 'verify' && latest) {
    const ready = latest.status === 'complete' && ['verified', 'partially_verified'].includes(latest.report_status ?? '')
    title = ready ? 'Next: preview the checkout change.' : 'Next: continue the verification.'
    reason = ready ? 'The latest session for this candidate has finished. Nothing reaches your checkout before you approve it.' : 'A session for this candidate is not finished, or did not support every obligation.'
    control = <Button variant="primary" onClick={() => open(ready ? 'application' : 'verification')}>{ready ? 'Open application' : 'Open verification'}</Button>
  } else if (first?.action === 'verify') control = <Button variant="primary" onClick={() => open('verification')}>Prepare verification</Button>
  else if (first?.action === 'approve') control = <Button variant="primary" onClick={() => setSheet('approve')}>Review the grant</Button>
  else if (first?.action === 'approve_outbound') control = <Button variant="primary" onClick={() => setSheet('outbound')}>Review the request</Button>
  else if (first?.action === 'advance_agent') control = <Button variant="primary" onClick={() => open('coding')}>Open the proposal</Button>
  else if (first?.action === 'extend_budget') control = <Button variant="primary" onClick={() => setSheet('budget')}>Raise the budget</Button>
  else if (first?.action === 'amend_plan') control = <Button variant="primary" onClick={() => void navigate(pageHref(session.project, 'plan', { plan: state.grant.plan, revision: state.grant.revision }))}>Open the plan</Button>
  else if (first && DIRECT[first.action]) control = <Button variant="primary" busy={step.isPending} onClick={() => run(first)}>{DIRECT[first.action].label}</Button>

  const replace = current?.find(item => item.action === 'replace_outbound')
  const failed = sheet === null ? step.error : null
  return <section className="next" aria-label="Next step">
    {next.error && !next.data ? <ErrorNotice title="The next step could not be read." error={next.error} onRetry={() => void next.refetch()} />
      : !current ? <Loading>Reading the next step…</Loading> : <>
        <p className="next-title">{title}</p>
        {reason ? <p className="muted">{reason}</p> : null}
        <div className="row">{control}
          {replace ? <Button busy={step.isPending} onClick={() => run(replace)}>{DIRECT.replace_outbound.label}</Button> : null}
          {has('cancel') ? <Button variant="quiet" onClick={() => setSheet('cancel')}>Cancel this Build</Button> : null}</div>
        {has('edit') ? <p className="muted">You can also edit the candidate yourself: <code>buildlens build edit</code></p> : null}
      </>}
    <WriteError error={failed} title="The step was refused. The Build is unchanged." />

    <ApprovalSheet request={sheet === 'approve' ? grantRequest(state.grant, view.grantDigest) : null} approveLabel="Approve this grant" busy={step.isPending} error={step.error} onClose={close}
      onApprove={confirmation => step.mutate({ path: 'approve', details: { confirmation } }, { onSuccess: close })}
      onRequestChanges={text => {
        drafts.set(planChangesDraft(state.grant.plan), text)
        void navigate(pageHref(session.project, 'plan', { plan: state.grant.plan, revision: state.grant.revision }))
      }} />
    <ApprovalSheet request={sheet === 'outbound' && state.agent?.pending ? outboundRequest(state.agent.pending) : null} approveLabel="Send this request" busy={step.isPending} error={step.error} onClose={close}
      onApprove={confirmation => step.mutate({ path: 'agent/generate', details: { confirmation } }, { onSuccess: close })} />
    <BudgetDialog session={session} view={view} open={sheet === 'budget'} onClose={() => setSheet(null)} />
    <Dialog open={sheet === 'cancel'} title="Cancel this Build?" onClose={close}>
      <p>The Build stops and cannot be continued. Its record and evidence are kept, and your checkout is not touched.</p>
      <WriteError error={step.error} />
      <div className="dialog-actions">
        <Button variant="danger" busy={step.isPending} onClick={() => step.mutate({ path: 'cancel' }, { onSuccess: close })}>Cancel this Build</Button>
        <Button variant="quiet" onClick={close}>Keep it</Button>
      </div>
    </Dialog>
  </section>
}
