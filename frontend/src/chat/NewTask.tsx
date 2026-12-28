import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useNavigate } from 'react-router'
import type { Mode } from '../api/chats'
import { keys } from '../api/keys'
import { listEntities, type Entity } from '../api/semantic'
import { useLink } from '../components/evidence/useLink'
import { useProject } from '../project/context'
import { WORK } from '../routes'
import { PageTitle } from '../shell/Page'
import { Icon, type IconName } from '../shell/icons'
import { ErrorNotice } from '../ui'
import { Composer } from './Composer'
import { useChatActions } from './context'
import { useTasks } from './useTasks'
import './chat.css'

type Idea = { text: string; mode: Mode; icon: IconName }

/** Something real to try, written with a name from this project. */
function ideas(items: Entity[]): Idea[] {
  const name = items.find(item => item.kind === 'symbol' && /^(async_)?(function|method)$/.test(item.symbol_kind ?? '') && !/(^|\/)(tests?|alembic|migrations|scripts|examples|docs)\/|(^|\/)test_|\.(test|config)\./.test(item.locator) && /^[a-z]\w{4,}$/i.test(item.name))?.name
  return [
    { text: 'How does this project start up?', mode: 'auto', icon: 'question' },
    ...name ? [
      { text: `What could break if I change ${name}?`, mode: 'auto', icon: 'impact' },
      { text: `Why could ${name} fail?`, mode: 'auto', icon: 'bug' },
      { text: `Add tests for ${name}`, mode: 'auto', icon: 'list' }] satisfies Idea[] : [],
  ]
}

export default function NewTask() {
  const { projectId, snapshotId, status, error, retry } = useProject()
  const navigate = useNavigate()
  const link = useLink()
  const { send } = useChatActions()
  const { waiting } = useTasks(projectId)
  const [start, setStart] = useState<Idea | null>(null)
  const parts = useQuery({ queryKey: keys.entities(projectId, snapshotId, { kind: 'symbol' }), enabled: Boolean(snapshotId), retry: false, queryFn: ({ signal }) => listEntities(projectId, snapshotId, { kind: 'symbol' }, 0, signal) })
  const list = useMemo(() => ideas(parts.data?.items ?? []), [parts.data])
  return <div className="new-task">
    <PageTitle title="New task" />
    <h2>What should we work on?</h2>
    {status === 'error' ? <ErrorNotice error={error} title="The project could not be read." onRetry={retry} /> : null}
    {status === 'none' ? <div className="notice"><p className="notice-title">BuildLens has not read this project yet.</p><p>It works from a recorded state of your code. Taking one changes no file.</p>
      <Link className="btn btn-primary button-link" to={link('setup')}>Set up this project</Link></div> : null}
    <Composer key={start?.text ?? ''} name={start ? `chat-new/${projectId}/${start.text}` : `chat-new/${projectId}`} start={start ?? undefined} focus side="below" disabled={!snapshotId}
      placeholder="Describe a problem, a question or a change" onSend={message => void navigate(link(`chat/${send(null, message)}`))} />
    {snapshotId ? <div className="new-task-lists">
      <section aria-labelledby="try-title"><h3 id="try-title">Try</h3><ul>{list.map(item => <li key={item.text}><button type="button" className="line-button" onClick={() => setStart(item)}><Icon name={item.icon} /><span>{item.text}</span></button></li>)}</ul></section>
      {waiting.length ? <section aria-labelledby="wait-title"><h3 id="wait-title">Waiting for you</h3><ul>{waiting.slice(0, 5).map(item => <li key={item.id}><Link className="line-button" to={item.to}><span className="attention" /><span>{item.title}<small>{item.waiting}</small></span></Link></li>)}</ul></section> : null}
    </div> : null}
    <nav className="new-task-more" aria-label="Pages with every option"><h3>Set one up in detail</h3><ul>{WORK.map(page => <li key={page.id}><Link to={link(page.id)}>{page.label}</Link></li>)}</ul></nav>
  </div>
}
