import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { getBuildPart, type BuildEvent, type OperatorSession, type RunView } from '../../api/build'
import { AsyncView, Button, DataTable, Dialog, Digest, MarginRow, Panel, StatusWord } from '../../ui'
import { phrase, when } from '../operator/paired'
import { WriteError } from '../operator/parts'
import { BudgetDialog } from './Budget'
import { runKey, useNextActions, useRunStep } from './useRun'

/** Read in one pass from the first event; a Build with more than this many steps says so. */
const LIMIT = 100

export function History({ session, view }: { session: OperatorSession; view: RunView }) {
  const { state } = view
  const { run } = state.grant
  const events = useQuery({ queryKey: runKey(session.project, run, 'events'), queryFn: ({ signal }) => getBuildPart<BuildEvent[]>(session.project, run, 'events', signal, { limit: LIMIT }) })
  const actions = useNextActions(session, run).data?.actions ?? []
  const step = useRunStep(session, view)
  const [target, setTarget] = useState<string | null>(null)
  const [budget, setBudget] = useState(false)
  const close = () => { setTarget(null); step.reset() }
  const can = (action: string) => actions.some(item => item.action === action)
  const live = !['cancelled', 'applied', 'approval_required'].includes(state.status)
  return <div className="stack">
    <Panel title="Checkpoints">
      <ol className="plain-list">{state.checkpoints.map((checkpoint, index) => {
        const current = checkpoint === state.checkpoint
        return <MarginRow as="li" key={checkpoint} margin={current ? <StatusWord tone="none">Current</StatusWord> : index === 0 ? 'Baseline' : `Edit ${index}`}>
          <div className="row"><Digest value={checkpoint} label="checkpoint digest" />
            {!current && can('rollback') ? <Button variant="quiet" onClick={() => setTarget(checkpoint)}>Go back to this</Button> : null}</div>
        </MarginRow>
      })}</ol>
    </Panel>
    <Panel title="Steps">
      <AsyncView query={events} loading="Loading steps…">{items => <DataTable caption={items.length === LIMIT ? `The first ${LIMIT} steps. Read later ones with "buildlens build events".` : 'Every recorded step, oldest first'}
        rows={items} rowKey={item => String(item.generation)} empty="No steps recorded." columns={[
          { id: 'n', header: 'Step', numeric: true, cell: item => item.generation },
          { id: 'at', header: 'Time', cell: item => when(item.created_at) },
          { id: 'action', header: 'Action', cell: item => phrase(item.action) },
          { id: 'state', header: 'State after it', cell: item => <Digest value={item.state_digest} label="state digest" /> },
        ]} />}</AsyncView>
    </Panel>
    {live || can('collect_workspace') ? <Panel title="Other actions"><div className="step-actions">
      {live ? <Button onClick={() => setBudget(true)}>Raise the budget</Button> : null}
      {can('collect_workspace') ? <><Button busy={step.isPending} onClick={() => step.mutate({ path: 'collect-workspace', details: { confirmation: view.digest } })}>Free workspace storage</Button>
        <span className="muted">Removes private objects no checkpoint uses. The record is kept.</span></> : null}
    </div></Panel> : null}
    {target ? null : <WriteError error={step.error} />}
    <BudgetDialog session={session} view={view} open={budget} onClose={() => setBudget(false)} />
    <Dialog open={target !== null} title="Go back to this checkpoint?" onClose={close}>
      <p>The private copy returns to this state, and tasks implemented after it open again. Verification of the current candidate will not cover the earlier one.</p>
      {target ? <p><Digest value={target} label="checkpoint digest" /></p> : null}
      <WriteError error={step.error} />
      <div className="dialog-actions">
        <Button variant="primary" busy={step.isPending} onClick={() => step.mutate({ path: 'rollback', details: { checkpoint: target } }, { onSuccess: close })}>Go back</Button>
        <Button variant="quiet" onClick={close}>Keep the current candidate</Button>
      </div>
    </Dialog>
  </div>
}
