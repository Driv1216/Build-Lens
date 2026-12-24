import { useNavigate, useLocation, Link } from 'react-router'
import { useInfiniteQuery } from '@tanstack/react-query'
import { listSnapshots } from '../api/jobs'
import { keys } from '../api/keys'
import { useProject } from '../project/context'
import { pageHref, pageOf } from '../routes'
import { ErrorNotice, Popover, SnapshotPicker, snapshotRevision, snapshotSummary } from '../ui'
import { Icon } from './icons'

/** Which project and which snapshot everything below describes. */
export function ScopeBar() {
  return <div className="scope"><ProjectMenu /><SnapshotMenu /></div>
}

function ProjectMenu() {
  const { project, projects, projectId } = useProject()
  const navigate = useNavigate()
  const { pathname } = useLocation()
  const label = project?.name ?? 'Unknown project'
  return <Popover className="scope-item" label={<><span className="scope-text">{label}</span><Icon name="down" /></>} name={`Project ${label}`}>
    {close => <div className="stack">
      <ul className="choice-list" aria-label="Projects">{projects.map(item => <li key={item.id}>
        <button type="button" className="choice" aria-current={item.id === projectId} onClick={() => { close(); void navigate(pageHref(item.id, pageOf(pathname) ?? 'home')) }}>
          <strong>{item.name}</strong><span className="muted">{item.root_path}</span></button></li>)}</ul>
      <Link to="/" onClick={close}>All projects</Link>
    </div>}
  </Popover>
}

function SnapshotMenu() {
  const { snapshot, pinned, status, latest } = useProject()
  if (status === 'none') return <span className="scope-item scope-text muted">No snapshot yet</span>
  if (status === 'loading' || (!snapshot && status === 'ready')) return <span className="scope-item scope-text muted">Loading snapshot…</span>
  if (!snapshot) return <span className="scope-item scope-text tone-fail">Snapshot not loaded</span>
  const old = pinned && latest && latest.sequence > snapshot.sequence
  const text = `Snapshot #${snapshot.sequence} ${pinned ? (old ? `(latest is #${latest.sequence})` : '(pinned)') : '(latest)'}`
  const revision = snapshotRevision(snapshotSummary(snapshot))
  return <Popover className="scope-item" label={<><span className="scope-text"><span className={old ? 'tone-warn' : undefined}>{text}</span><span className="scope-revision muted"> {revision}</span></span><Icon name="down" /></>} name={`${text} ${revision}`.trim()}>
    {close => <SnapshotList close={close} />}
  </Popover>
}

function SnapshotList({ close }: { close: () => void }) {
  const { projectId, latest, pinned, snapshotId, choose } = useProject()
  const list = useInfiniteQuery({
    queryKey: keys.snapshotList(projectId), initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => listSnapshots(projectId, pageParam, signal),
    getNextPageParam: page => page.next_cursor,
  })
  return <div className="stack">
    {list.error ? <ErrorNotice error={list.error} title="The snapshot list could not be read." onRetry={() => void list.refetch()} /> : null}
    <SnapshotPicker snapshots={list.data?.pages.flatMap(page => page.items) ?? []} latest={latest ? snapshotSummary(latest) : null}
      selected={pinned ? snapshotId : null} onChoose={id => { choose(id); close() }}
      more={list.hasNextPage ? { busy: list.isFetchingNextPage, load: () => void list.fetchNextPage() } : null} />
  </div>
}
