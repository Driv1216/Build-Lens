import { Link, useSearchParams } from 'react-router'
import { listBuilds, type BuildSummary, type OperatorSession } from '../../api/build'
import { keys } from '../../api/keys'
import { useProject } from '../../project/context'
import { pageHref } from '../../routes'
import { SessionGate } from '../../session/SessionGate'
import { Page } from '../../shell/Page'
import { EmptyState, Panel, StatusWord } from '../../ui'
import { CursorTable } from '../operator/parts'
import { useCursorList, when } from '../operator/paired'
import { RunView } from './RunView'
import { runWord } from './words'
import './build.css'

export function BuildPage() {
  const { projectId } = useProject()
  const run = useSearchParams()[0].get('run')
  return <Page title="Build" description="An approved plan is implemented in a private copy, verified separately, and applied to your checkout only when you say so."
    actions={run ? <Link to={pageHref(projectId, 'build')}>All Builds</Link> : null}>
    <SessionGate>{session => run ? <RunView key={run} session={session} run={run} /> : <Builds session={session} />}</SessionGate>
  </Page>
}

function Builds({ session }: { session: OperatorSession }) {
  const { project } = session
  const query = useCursorList<BuildSummary>(keys.paired(project, 'builds'), (cursor, signal) => listBuilds(project, cursor, signal))
  return <Panel title="Builds">
    <CursorTable query={query} loading="Loading Builds…" caption="Newest first. A project has at most one unfinished Build." rowKey={item => item.id}
      empty={<EmptyState title="No Builds yet." action={<Link to={pageHref(project, 'plan')}>Open plans</Link>}>
        <p>A Build starts from an approved strategy of a published plan.</p></EmptyState>}
      columns={[
        { id: 'created', header: 'Created', cell: item => <Link to={pageHref(project, 'build', { run: item.id })}>{when(item.created_at)}</Link> },
        { id: 'status', header: 'Status', cell: item => { const { word, tone } = runWord(item.status); return <StatusWord tone={tone}>{word}</StatusWord> } },
        { id: 'plan', header: 'Plan', cell: item => <Link to={pageHref(project, 'plan', { plan: item.plan, revision: item.revision })}>Open revision</Link> },
        { id: 'id', header: 'ID', cell: item => <code title={item.id}>{item.id.slice(0, 8)}</code> },
      ]} />
  </Panel>
}
