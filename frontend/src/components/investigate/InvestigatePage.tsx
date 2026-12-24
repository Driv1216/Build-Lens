import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'
import { investigationHistory } from '../../api/investigations'
import { useProject } from '../../project/context'
import { Page } from '../../shell/Page'
import { AsyncView, DataTable, EmptyState, Panel, StatusWord } from '../../ui'
import { sentence } from '../evidence/format'
import { useAddress } from '../evidence/useExhibit'
import { useLink } from '../evidence/useLink'
import { visible } from '../evidence/visible'
import '../evidence/evidence.css'
import './investigate.css'
import { Run } from './Run'
import { runsKey } from './runKeys'
import { StartForm } from './StartForm'
import { STATUS } from './words'

export function InvestigatePage() {
  const { projectId, project, snapshotId } = useProject()
  const [params, change] = useAddress()
  const link = useLink()
  const run = params.get('run') ?? ''
  return <Page className="case" title="Investigate" description="Follow a symptom or a question through the code. Every finding keeps what speaks against it."
    actions={run ? <Link to={link('investigate')}>All investigations</Link> : null}>
    {run ? <Run key={run} id={run} /> : project ? <>
      <Panel title="New investigation">{snapshotId ? <StartForm locator={params.get('locator') ?? ''} onStarted={state => change({ run: state.id, locator: null })} />
        : <EmptyState title="No snapshot yet." action={<Link to={link('home')}>Take a snapshot from Readiness</Link>}><p>An investigation reads one exact state of the code.</p></EmptyState>}</Panel>
      <History key={projectId} /></> : null}
  </Page>
}

function History() {
  const { projectId } = useProject()
  const link = useLink()
  const history = useQuery({ queryKey: runsKey(projectId), queryFn: ({ signal }) => investigationHistory(projectId, signal) })
  return <Panel title="Earlier investigations">
    <AsyncView query={history} loading="Loading earlier investigations…" errorTitle="The earlier investigations could not be read." empty={{ when: value => !value.length, view: <p className="muted">Nothing has been investigated yet.</p> }}>{value => <>
      <DataTable caption="Investigations, newest first" empty="Nothing has been investigated yet." rows={value} rowKey={item => item.id} columns={[
        { id: 'question', header: 'Question', cell: item => <Link to={link('investigate', { run: item.id })}>{visible(item.question)}</Link>, sortValue: item => item.question },
        { id: 'status', header: 'Status', cell: item => { const status = STATUS[item.status as keyof typeof STATUS]; return <StatusWord tone={status?.tone ?? 'none'}>{status?.text ?? sentence(item.status)}</StatusWord> }, sortValue: item => item.status },
      ]} />
      {value.length >= 30 ? <p className="muted">The newest 30 are listed.</p> : null}</>}</AsyncView></Panel>
}
