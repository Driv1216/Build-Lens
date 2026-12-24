import { useState } from 'react'
import { getTree } from '../../api/architecture'
import { AsyncView } from '../../ui'
import { plural } from '../evidence/format'
import { visible } from '../evidence/visible'
import { useArch, useSelection } from './useScope'
import { COVERAGE, kindWord, label } from './words'

/** Folders and files, opened one level at a time. Containment only: it says nothing about design. */
export function Tree({ revision }: { revision: string }) {
  return <nav className="split-list arch-tree" aria-label="Folders and files"><h2>Folders and files</h2><div className="split-scroll"><Level revision={revision} parent={null} /></div></nav>
}

function Level({ revision, parent }: { revision: string; parent: string | null }) {
  const { node, select } = useSelection()
  const [open, setOpen] = useState<ReadonlySet<string>>(new Set())
  const tree = useArch(revision, ['tree', parent], (project, snapshot, signal) => getTree(project, snapshot, parent, signal))
  const toggle = (key: string) => setOpen(current => { const next = new Set(current); if (!next.delete(key)) next.add(key); return next })
  return <AsyncView query={tree} loading="Loading…" errorTitle="This folder could not be read." empty={{ when: value => !value.children.length, view: <p className="muted">Empty.</p> }}>{value =>
    <ul className="pick-list">{value.children.map(child => {
      const expandable = child.kind === 'workspace' || child.kind === 'container'
      const gap = COVERAGE[child.coverage_state]
      const findings = value.diagnostic_counts[child.key]
      return <li key={child.key}>
        <div className="tree-row">
          {expandable ? <button type="button" className="tree-toggle" aria-label={child.key === 'workspace:.' ? 'Repository root contents' : `${visible(child.name)} contents`} aria-expanded={open.has(child.key)} onClick={() => toggle(child.key)}><span aria-hidden="true">{open.has(child.key) ? '▾' : '▸'}</span></button> : <span className="tree-toggle" />}
          <button type="button" className="pick" aria-current={node === child.key ? 'true' : undefined} onClick={() => select(child.key)}>
            <span>{child.key === 'workspace:.' ? label(child.key) : visible(child.name)}</span>
            {expandable ? <span className="pick-kind">{kindWord(child)}</span> : null}{gap ? <span className="pick-kind">{gap.short}</span> : null}{findings ? <span className="pick-kind">{plural(findings, 'finding')}</span> : null}
          </button></div>
        {expandable && open.has(child.key) ? <div className="tree-level"><Level revision={revision} parent={child.key} /></div> : null}
      </li>
    })}</ul>}</AsyncView>
}
