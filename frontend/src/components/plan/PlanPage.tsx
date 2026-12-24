import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router'
import { createPlan, getPlans } from '../../api/planning'
import { keys } from '../../api/keys'
import { useProject } from '../../project/context'
import { Page } from '../../shell/Page'
import { AsyncView, DataTable, EmptyState, Panel, StatusWord } from '../../ui'
import { useAddress } from '../evidence/useExhibit'
import { useLink } from '../evidence/useLink'
import { visible } from '../evidence/visible'
import '../evidence/evidence.css'
import { IntentForm } from './IntentForm'
import './plan.css'
import { STATUS } from './planWords'
import { PublishedPlan } from './PublishedPlan'
import { WorkingPlan } from './WorkingPlan'

export function PlanPage() {
  const { project } = useProject()
  const [params, change] = useAddress()
  const link = useLink()
  const plan = params.get('plan') ?? ''
  const revision = params.get('revision') ?? ''
  return <Page className="case" title="Plan" description="Decide what to change, with the evidence beside it. Nothing here edits your code."
    actions={plan ? <Link to={link('plan')}>All plans</Link> : null}>
    {plan ? revision
      ? <PublishedPlan key={`${plan}/${revision}`} plan={plan} revision={revision} onRevision={value => change({ revision: value, evidence: null })} />
      : <WorkingPlan key={plan} plan={plan} onRevision={value => change({ revision: value, evidence: null })} />
      : project ? <Start /> : null}
  </Page>
}

function Start() {
  const { projectId, snapshotId } = useProject()
  const [, change] = useAddress()
  const link = useLink()
  const client = useQueryClient()
  const plans = useQuery({ queryKey: keys.plans(projectId), queryFn: ({ signal }) => getPlans(projectId, signal) })
  return <>
    <Panel title="New plan">
      {snapshotId ? <IntentForm name={`plan-new/${projectId}`} submitLabel="Create the plan" onSave={async (intent, requestId) => {
        const value = await createPlan(projectId, intent, requestId)
        void client.invalidateQueries({ queryKey: keys.plans(projectId) })
        change({ plan: value.id })
        return value
      }} /> : <EmptyState title="No snapshot yet." action={<Link to={link('home')}>Take a snapshot from Readiness</Link>}><p>A plan is made for one exact state of the code.</p></EmptyState>}
    </Panel>
    <Panel title="Plans in this project">
      <AsyncView query={plans} loading="Loading plans…" errorTitle="The plans could not be read." empty={{ when: value => !value.length, view: <p className="muted">No plan has been made yet.</p> }}>{value => <>
        <DataTable caption="Plans, newest first" empty="No plan has been made yet." rows={value} rowKey={item => item.id} columns={[
          { id: 'objective', header: 'What should change', cell: item => <Link to={link('plan', { plan: item.id, revision: item.status === 'published' ? item.parent : null })}>{visible(item.objective)}</Link>, sortValue: item => item.objective },
          { id: 'status', header: 'Status', cell: item => <StatusWord tone={STATUS[item.status]?.tone ?? 'none'}>{STATUS[item.status]?.text ?? item.status}</StatusWord>, sortValue: item => STATUS[item.status]?.text ?? item.status },
          { id: 'snapshot', header: 'Made for', cell: item => item.snapshot_id === snapshotId ? 'This snapshot' : 'Another snapshot', sortValue: item => item.snapshot_id === snapshotId ? 0 : 1 },
        ]} />
        {value.length >= 30 ? <p className="muted">The newest 30 are listed.</p> : null}</>}</AsyncView>
    </Panel>
  </>
}
