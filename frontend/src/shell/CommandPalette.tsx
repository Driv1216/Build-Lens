import { useDeferredValue, useId, useMemo, useState, type KeyboardEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useNavigate } from 'react-router'
import { listSnapshots } from '../api/jobs'
import { keys } from '../api/keys'
import { getPlans } from '../api/planning'
import { listEntities } from '../api/semantic'
import { useProject } from '../project/context'
import { GROUPS, pageHref } from '../routes'
import { Dialog, snapshotRevision } from '../ui'

type Item = { id: string; group: string; label: string; detail?: string; to: string }

function matches(item: Item, words: string[]): boolean {
  const text = `${item.label} ${item.detail ?? ''} ${item.group}`.toLowerCase()
  return words.every(word => text.includes(word))
}

/**
 * Goes to a page, project, snapshot, plan or entity. It only navigates: nothing that changes
 * state, and no approval, may ever be added here.
 */
export function CommandPalette({ open, onClose }: { open: boolean; onClose: () => void }) {
  return <Dialog open={open} title="Go to" onClose={onClose} className="palette"><Palette onClose={onClose} /></Dialog>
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
  const plans = useQuery({ queryKey: keys.plans(projectId), queryFn: ({ signal }) => getPlans(projectId, signal) })
  const entities = useQuery({
    queryKey: keys.entities(projectId, snapshotId, { q: search }), enabled: Boolean(snapshotId) && search.length >= 2, retry: false,
    queryFn: ({ signal }) => listEntities(projectId, snapshotId, { q: search }, 0, signal),
  })
  const items = useMemo(() => {
    const words = search.toLowerCase().split(/\s+/).filter(Boolean)
    const fixed: Item[] = [
      ...GROUPS.flatMap(group => group.pages.map(page => ({ id: `page-${page.id}`, group: 'Pages', label: page.label, detail: group.label === page.label ? undefined : group.label, to: pageHref(projectId, page.id, { snapshot: pin }) }))),
      ...projects.filter(item => item.id !== projectId).map(item => ({ id: `project-${item.id}`, group: 'Projects', label: item.name, detail: item.root_path, to: pageHref(item.id, 'home') })),
      ...(plans.data ?? []).slice(0, 20).map(item => ({ id: `plan-${item.id}`, group: 'Plans', label: item.objective, to: pageHref(projectId, 'plan', { plan: item.id }) })),
      ...(snapshots.data?.items ?? []).map(item => ({ id: `snapshot-${item.id}`, group: 'Snapshots', label: `Snapshot #${item.sequence}`, detail: snapshotRevision(item), to: pageHref(projectId, 'home', { snapshot: item.id }) })),
    ]
    const found: Item[] = fixed.filter(item => (words.length ? matches(item, words) : item.group === 'Pages' || item.group === 'Projects'))
    for (const entity of (search.length >= 2 ? entities.data?.items ?? [] : []).slice(0, 12)) {
      found.push({ id: `entity-${entity.entity_key}`, group: 'Entities', label: entity.qualified_name ?? entity.name, detail: `${entity.kind.replaceAll('_', ' ')} · ${entity.locator}`, to: pageHref(projectId, 'explore', { entity: entity.entity_key, snapshot: pin }) })
    }
    return found
  }, [search, projects, projectId, pin, plans.data, snapshots.data, entities.data])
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
    <input type="text" role="combobox" aria-expanded="true" aria-controls={`${id}-list`} aria-autocomplete="list" autoFocus autoComplete="off" spellCheck={false}
      aria-label="Page, project, snapshot, plan or entity" aria-activedescendant={items.length ? `${id}-${active}` : undefined}
      placeholder="Page, project, snapshot, plan or entity" value={text}
      onChange={event => { setText(event.target.value); setIndex(0) }} onKeyDown={onKeyDown} />
    <div role="listbox" id={`${id}-list`} aria-label="Destinations" className="palette-list">
      {groups.map(group => <div key={group} role="group" aria-labelledby={`${id}-${group}`}>
        <p id={`${id}-${group}`} className="palette-group">{group}</p>
        {items.map((item, position) => item.group !== group ? null
          : <div key={item.id} id={`${id}-${position}`} role="option" aria-selected={position === active} className="palette-option"
            onPointerMove={() => setIndex(position)} onClick={() => go(item)}>
            <span>{item.label}</span>{item.detail ? <span className="muted">{item.detail}</span> : null}</div>)}
      </div>)}
    </div>
    {items.length === 0 ? <p className="muted" role="status">{entities.isFetching ? 'Searching entities…' : `Nothing matches “${search}”.`}</p> : null}
  </>
}
