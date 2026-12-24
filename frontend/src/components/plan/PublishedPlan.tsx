import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router'
import { keys } from '../../api/keys'
import { exportRevision, getRevision, revisePlan, verifyRevision, type Retained } from '../../api/planning'
import { useProject } from '../../project/context'
import { useSession } from '../../session/context'
import { Button, Digest, EmptyState, ErrorNotice, Panel, StatusWord, Verdict } from '../../ui'
import { PrepareBuild } from '../build/PrepareBuild'
import { CodeList, Disclosure } from '../evidence/Codes'
import { ReadView } from '../evidence/ReadView'
import { useLink } from '../evidence/useLink'
import { visible } from '../evidence/visible'
import { StrategyReview } from '../knowledge/StrategyReview'
import { download, planMarkdown } from './exportPlan'
import { IntentForm } from './IntentForm'
import { OtherSnapshot } from './OtherSnapshot'
import { PlanDocument } from './PlanDocument'
import { planKey } from './planKeys'
import { AUTHORITY, revisionStanding } from './planWords'
import { RevisionPicker } from './RevisionPicker'

/** One stored revision: read it, approve one strategy, prepare a Build, or revise it. */
export function PublishedPlan({ plan, revision, onRevision }: { plan: string; revision: string; onRevision: (revision: string | null) => void }) {
  const { projectId } = useProject()
  const { state, openPairing } = useSession()
  const paired = state.status === 'paired' && state.session.project === projectId
  const query = useQuery({ queryKey: planKey(projectId, plan, 'revisions', revision, paired ? 'paired' : 'open'), queryFn: ({ signal }) => getRevision(projectId, plan, revision, signal) })
  return <><RevisionPicker plan={plan} revision={revision} onRevision={onRevision} />
    <ReadView query={query} loading="Loading the revision…" errorTitle="The revision could not be read.">{value => 'access' in value
      ? <EmptyState title="This revision includes an image." action={state.status === 'disabled' ? null : <Button onClick={openPairing}>Pair this browser</Button>}><p>Images are shown only to a browser that is paired with the project.</p></EmptyState>
      : <Revision plan={plan} retained={value} onRevision={onRevision} />}</ReadView></>
}

function Revision({ plan, retained, onRevision }: { plan: string; retained: Retained; onRevision: (revision: string | null) => void }) {
  const { projectId } = useProject()
  const link = useLink()
  const client = useQueryClient()
  const { revision } = retained
  const [revising, setRevising] = useState<{ extra: string } | null>(null)
  const check = useMutation({ mutationFn: () => verifyRevision(projectId, plan, revision.id) })
  const json = useMutation({ mutationFn: () => exportRevision(projectId, plan, revision.id), onSuccess: value => download(value, revision.id, 'json') })
  const standing = revisionStanding(retained)
  const changed = retained.changed_authority ?? []
  return <>
    <div className="subject"><h2>{visible(revision.intent.objective)}</h2></div>
    <OtherSnapshot id={revision.intent.snapshot_id} />
    <Verdict tone={standing.tone} status={standing.text} reason={standing.reason} gaps={revision.gaps.length}>
      {changed.length ? <p>Rebuilt since: {changed.map(item => AUTHORITY[item] ?? item.replaceAll('_', ' ')).join(', ')}.</p> : null}
      {revision.gaps.length ? <CodeList codes={revision.gaps} /> : null}
      <div className="row"><Button variant={retained.freshness === 'current' ? 'secondary' : 'primary'} onClick={() => setRevising(value => value ? null : { extra: '' })} aria-expanded={Boolean(revising)}>Revise this plan</Button>
        <Button busy={check.isPending} onClick={() => check.mutate()}>Check the evidence again</Button>
        <Link to={link('explain', { kind: 'plan', parent: plan, run: revision.id })}>Explain this revision</Link></div>
      {check.error ? <ErrorNotice error={check.error} title="The evidence could not be checked." /> : null}
      {check.data ? <div role="status" className="stack-tight"><p>{check.data.evidence_verification === 'verified_retained_scope'
        ? <StatusWord tone="ok">The stored evidence still matches its record</StatusWord> : <StatusWord tone="warn">Part of the evidence could not be checked</StatusWord>}</p>
        <CodeList codes={check.data.verification_gaps ?? []} /></div> : null}
    </Verdict>
    {revising ? <Panel title="Revise this plan"><p className="muted">This makes a new working draft for the snapshot the page is on. The revision below stays as it is.</p>
      <IntentForm key={revising.extra} name={`plan-revise/${revision.id}/${revising.extra}`} previous={revision.intent} extra={revising.extra} submitLabel="Create the new draft" onCancel={() => setRevising(null)}
        onSave={async (intent, requestId) => {
          const next = await revisePlan(projectId, plan, revision.id, intent, requestId)
          void client.invalidateQueries({ queryKey: keys.plans(projectId) })
          onRevision(null)
          return next
        }} /></Panel> : null}
    <PlanDocument content={revision} freshness={retained.freshness === 'current' ? undefined : <StatusWord tone="warn">Rebuilt since this revision</StatusWord>} />
    <StrategyReview project={projectId} plan={plan} retained={retained} />
    <PrepareBuild project={projectId} plan={plan} retained={retained} onRequestChanges={extra => setRevising({ extra })} />
    <Disclosure label="Revision record"><dl className="record"><dt>Revision</dt><dd><code>{revision.id}</code></dd><dt>Digest</dt><dd><Digest value={retained.digest} label="revision digest" /></dd><dt>Contract</dt><dd><code>{revision.contract}</code></dd></dl>
      <div className="row"><Button busy={json.isPending} onClick={() => json.mutate()}>Export JSON</Button>
        <Button onClick={() => download(new Blob([planMarkdown(retained)], { type: 'text/markdown;charset=utf-8' }), revision.id, 'md')}>Export Markdown</Button></div>
      {json.error ? <ErrorNotice error={json.error} title="The export failed." /> : null}</Disclosure>
  </>
}
