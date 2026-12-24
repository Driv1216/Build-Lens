import type { FormEvent } from 'react'
import { useMutation } from '@tanstack/react-query'
import { canonicalDigest, type BuildBudget, type OperatorSession, type RunView } from '../../api/build'
import { ApprovalSheet, Button, Dialog, ErrorNotice, TextArea, TextField } from '../../ui'
import { useRunStep } from './useRun'
import { amount, unit } from './words'

type Proposal = { value: { run: string; previous_grant: string; generation: number; requested: BuildBudget; reason: string }; digest: string }

/** Raises limits only. The server refuses a lower limit or one above its own ceiling. */
export function BudgetDialog({ session, view, open, onClose }: { session: OperatorSession; view: RunView; open: boolean; onClose: () => void }) {
  const { grant, generation } = view.state
  const step = useRunStep(session, view)
  const review = useMutation({ mutationFn: async (value: Proposal['value']): Promise<Proposal> => ({ value, digest: await canonicalDigest(value) }) })
  const close = () => { review.reset(); step.reset(); onClose() }
  const names = Object.keys(grant.budget.work)

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    const work = Object.fromEntries(names.map(name => [name, Number(form.get(name))]))
    const profile = names.some(name => work[name] !== grant.budget.work[name]) ? 'extended' : grant.budget.profile
    review.mutate({ run: grant.run, previous_grant: view.grantDigest, generation, reason: String(form.get('reason')).trim(), requested: { ...grant.budget, profile, work } })
  }
  const proposal = review.data
  const raised = proposal ? names.filter(name => proposal.value.requested.work[name] !== grant.budget.work[name]) : []
  return <>
    <Dialog open={open && !proposal} title="Raise the budget" onClose={close}>
      <form className="form" onSubmit={submit}>
        <p className="muted">Work already done keeps counting. A limit can only go up.</p>
        <div className="form-row">{names.map(name => <TextField key={name} name={name} type="number" required label={unit(name)}
          min={grant.budget.work[name]} defaultValue={grant.budget.work[name]} hint={view.state.used[name] === undefined ? undefined : `Used ${amount('', view.state.used[name])}`} />)}</div>
        <TextArea name="reason" label="Why more is needed" required maxLength={1000} rows={2} />
        {review.error ? <ErrorNotice error={review.error} /> : null}
        <div className="dialog-actions"><Button type="submit" variant="primary" busy={review.isPending}>Review the new limits</Button><Button variant="quiet" onClick={close}>Cancel</Button></div>
      </form>
    </Dialog>
    <ApprovalSheet request={open && proposal ? {
      title: 'Approve a larger budget', digest: proposal.digest, effect: <p>Raises the limits of this Build. It does not widen the files it may change.</p>,
      scope: [...(raised.length ? raised.map(name => ({ label: unit(name), value: `${amount(name, grant.budget.work[name])} to ${amount(name, proposal.value.requested.work[name])}` })) : [{ label: 'Limits', value: 'Nothing was raised' }]),
        { label: 'Reason', value: proposal.value.reason }],
      notProven: ['That the Build will finish within the new limits.'],
    } : null} approveLabel="Approve the new limits" busy={step.isPending} error={step.error} onClose={close}
      onApprove={confirmation => { if (proposal) step.mutate({ path: 'extend-budget', details: { confirmation, proposal: proposal.value } }, { onSuccess: close }) }} />
  </>
}
