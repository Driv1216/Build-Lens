import { useDeferredValue, useId, useMemo, useState, type KeyboardEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useNavigate } from 'react-router'
import { listSnapshots } from '../api/jobs'
import { keys } from '../api/keys'
import { listEntities } from '../api/semantic'
import { useTasks } from '../chat/useTasks'
import { useProject } from '../project/context'
import { pageHref, pageInfo, TOOLS, WORK, type PageId } from '../routes'
import { Dialog, snapshotRevision } from '../ui'
import { Icon, type IconName } from './icons'
import { MAC } from './platform'

const START_ICONS: Partial<Record<PageId, IconName>> = { ask: 'question', explain: 'chat', investigate: 'bug', impact: 'impact', plan: 'list', build: 'hammer', reviews: 'eye' }

type Item = { id: string; group: string; label: string; detail?: string; icon: IconName; to: string }

function matches(item: Item, words: string[]): boolean {
  const text = `${item.label} ${item.detail ?? ''} ${item.group}`.toLowerCase()
  return words.every(word => text.includes(word))
}

/**
 * Goes to a task, tool, project, snapshot or part of the code. It only navigates: nothing that changes
 * state, and no approval, may ever be added here.
 */
export function CommandPalette({ open, onClose }: { open: boolean; onClose: () => void }) {
  return <Dialog open={open} title="Search" onClose={onClose} className="palette"><Palette onClose={onClose} /></Dialog>
}

function Palette({ onClose }: { onClose: () => void }) {
  const id = useId()
  const navigate = useNavigate()
  const { projectId, projects, snapshotId, pinned } = useProject()
  const [text, setText] = useState('')
  const [index, setIndex] = useState(0)
  const search = useDeferredValue(text.trim())
  const pin = pinned ? snapshotId : undefined
  const snapshots = useQuery({ queryKey: [...keys.snapshotList(projectId), 'recent'], queryFn: ({ signal }) => listSnapshots(projectId, null, signal) })
  const { waiting, recent, elsewhere } = useTasks(projectId)
  const entities = useQuery({
    queryKey: keys.entities(projectId, snapshotId, { q: search }), enabled: Boolean(snapshotId) && search.length >= 2, retry: false,
    queryFn: ({ signal }) => listEntities(projectId, snapshotId, { q: search }, 0, signal),
  })
  const items = useMemo(() => {
    const words = search.toLowerCase().split(/\s+/).filter(Boolean)
    const fixed: Item[] = [
      ...[pageInfo('home'), ...WORK].map(page => ({ id: `page-${page.id}`, group: 'Start', label: page.label, icon: page.id === 'home' ? 'plus' as const : START_ICONS[page.id] ?? 'right', to: pageHref(projectId, page.id, { snapshot: pin }) })),
      ...TOOLS.flatMap(group => group.tools.flatMap(tool => tool.pages.map((page, index) => ({ id: `page-${page.id}`, group: 'Tools', label: page.label, detail: index ? tool.label : tool.hint, icon: tool.icon, to: pageHref(projectId, page.id, { snapshot: pin }) })))),
      ...[...waiting, ...recent, ...elsewhere].map(task => ({ id: `task-${task.id}`, group: 'Tasks', label: task.title, detail: task.waiting ?? task.age, icon: 'chat' as const, to: task.to })),
      ...projects.filter(item => item.id !== projectId).map(item => ({ id: `project-${item.id}`, group: 'Projects', label: item.name, detail: item.root_path, icon: 'folder' as const, to: pageHref(item.id, 'home') })),
      ...(snapshots.data?.items ?? []).map(item => ({ id: `snapshot-${item.id}`, group: 'Snapshots', label: `Snapshot #${item.sequence}`, detail: snapshotRevision(item), icon: 'layers' as const, to: pageHref(projectId, 'setup', { snapshot: item.id }) })),
    ]
    const found: Item[] = fixed.filter(item => (words.length ? matches(item, words) : item.group !== 'Snapshots'))
    for (const entity of (search.length >= 2 ? entities.data?.items ?? [] : []).slice(0, 12)) {
      found.push({ id: `entity-${entity.entity_key}`, group: 'Code', icon: 'code' as const, label: entity.qualified_name ?? entity.name, detail: entity.locator, to: pageHref(projectId, 'explore', { entity: entity.entity_key, snapshot: pin }) })
    }
    return found
  }, [search, projects, projectId, pin, waiting, recent, elsewhere, snapshots.data, entities.data])
  const active = Math.min(index, items.length - 1)

  function go(item: Item | undefined) {
    if (!item) return
    onClose()
    void navigate(item.to)
  }
  function onKeyDown(event: KeyboardEvent) {
    const step = { ArrowDown: 1, ArrowUp: -1 }[event.key]
    if (step && items.length) {
      event.preventDefault()
      const next = (active + step + items.length) % items.length
      setIndex(next)
      document.getElementById(`${id}-${next}`)?.scrollIntoView?.({ block: 'nearest' })
    } else if (event.key === 'Enter') { event.preventDefault(); go(items[active]) }
  }
  const groups = [...new Set(items.map(item => item.group))]
  return <>
    <div className="palette-field"><Icon name="search" size={18} /><input type="text" role="combobox" aria-expanded="true" aria-controls={`${id}-list`} aria-autocomplete="list" autoFocus autoComplete="off" spellCheck={false}
      aria-label="Search tasks, tools and code" aria-activedescendant={items.length ? `${id}-${active}` : undefined}
      placeholder="Search tasks, tools and code" value={text}
      onChange={event => { setText(event.target.value); setIndex(0) }} onKeyDown={onKeyDown} /></div>
    <div role="listbox" id={`${id}-list`} aria-label="Destinations" className="palette-list">
      {groups.map(group => <div key={group} role="group" aria-labelledby={`${id}-${group}`}>
        <p id={`${id}-${group}`} className="palette-group">{group}</p>
        {items.map((item, position) => item.group !== group ? null
          : <div key={item.id} id={`${id}-${position}`} role="option" aria-selected={position === active} className="palette-option"
            onPointerMove={() => setIndex(position)} onClick={() => go(item)}>
            <Icon name={item.icon} /><span>{item.label}</span>{item.detail ? <span className="muted">{item.detail}</span> : null}</div>)}
      </div>)}
    </div>
    {items.length === 0 ? <p className="palette-none" role="status">{entities.isFetching ? 'Searching the code…' : `Nothing matches “${search}”.`}</p> : null}
    <p className="palette-keys" aria-hidden="true"><span><kbd>↑</kbd><kbd>↓</kbd>move</span><span><kbd>↵</kbd>open</span><span><kbd>esc</kbd>close</span><span><kbd>{MAC ? '⌘B' : 'Ctrl B'}</kbd>sidebar</span><span><kbd>/</kbd>actions in a message</span><span><kbd>@</kbd>files in a message</span></p>
  </>
}
