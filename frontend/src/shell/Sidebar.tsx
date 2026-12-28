import { useId } from 'react'
import { useNavigate, useLocation, Link, NavLink } from 'react-router'
import { useTasks, type TaskRow } from '../chat/useTasks'
import { useProject } from '../project/context'
import { pageHref, pageOf, toolOf, TOOLS, type PageId } from '../routes'
import { Button, Menu } from '../ui'
import { Icon } from './icons'
import { MAC } from './platform'
import { ProjectMenu } from './ScopeBar'
import { ThemeMenu } from './ThemeMenu'

const CHOICES = TOOLS.flatMap(group => group.tools.map(({ label, icon, pages }) => ({ id: pages[0].id, label, icon, group: group.label })))

/** The way in: a new task, search, the tools, and the tasks of this project. */
export function Sidebar({ onHide, onSearch }: { onHide: () => void; onSearch: () => void }) {
  const { projectId, pinned, snapshotId } = useProject()
  const { pathname } = useLocation()
  const navigate = useNavigate()
  const snapshot = pinned ? snapshotId : undefined
  const tool = toolOf(pageOf(pathname))
  return <><button type="button" className="side-scrim" tabIndex={-1} aria-hidden="true" onClick={onHide} />
    <nav className="side" aria-label="Project" onKeyDown={event => { if (event.key === 'Escape') onHide() }}>
      <div className="side-head"><ProjectMenu />
        <button type="button" className="icon-button" aria-label="Hide the sidebar" onClick={onHide}><Icon name="sidebar" /></button></div>
      <NavLink end className="nav-item" to={pageHref(projectId, 'home', { snapshot })}><Icon name="plus" /><span>New task</span></NavLink>
      <button type="button" className="nav-item" aria-keyshortcuts={MAC ? 'Meta+K' : 'Control+K'} onClick={onSearch}><Icon name="search" /><span>Search</span><kbd aria-hidden="true">{MAC ? '⌘K' : 'Ctrl K'}</kbd></button>
      <Menu label="Tools" className={tool ? 'nav-item is-here' : 'nav-item'} choices={CHOICES} value={tool?.pages[0].id ?? ''}
        onChoose={id => void navigate(pageHref(projectId, id as PageId, { snapshot }))}><Icon name="grid" /><span>Tools</span><Icon name="down" size={13} /></Menu>
      <Tasks />
      <ThemeMenu />
    </nav></>
}

function Tasks() {
  const { projectId } = useProject()
  const { waiting, recent, elsewhere, error, retry } = useTasks(projectId)
  return <div className="side-tasks">
    {error ? <div className="side-note"><p>Your tasks could not be read.</p><Button variant="quiet" onClick={retry}>Try again</Button></div> : null}
    <TaskGroup title="Waiting for you" tasks={waiting} />
    <TaskGroup title="Recent" tasks={recent} />
    <TaskGroup title="Started on their own page" tasks={elsewhere} />
  </div>
}

function TaskGroup({ title, tasks }: { title: string; tasks: TaskRow[] }) {
  const id = useId()
  const { pathname, search } = useLocation()
  if (!tasks.length) return null
  const here = (to: string) => (to.includes('/chat/') ? to.split('?')[0] === pathname : (pathname + search).startsWith(to))
  return <section aria-labelledby={id}><h2 id={id}>{title}</h2>
    <ul>{tasks.map(task => <li key={task.id}><Link className="nav-item" to={task.to} title={task.waiting ?? undefined} aria-current={here(task.to) ? 'page' : undefined}>
      <span>{task.title}</span>{task.waiting ? <><span className="attention" /><span className="visually-hidden">{task.waiting}</span></> : <small>{task.age}</small>}</Link></li>)}</ul></section>
}
