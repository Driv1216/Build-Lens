import { useMemo } from 'react'
import { getMatrix, type Matrix } from '../../api/architecture'
import { Button } from '../../ui'
import { plural } from '../evidence/format'
import { ReadView } from '../evidence/ReadView'
import { useAddress } from '../evidence/useExhibit'
import { ClassSetField } from './ClassSetField'
import { NodeButton } from './EdgeRows'
import { Tree } from './Tree'
import { useArch, useClassSet } from './useScope'
import { classSetText, label, shortLabel } from './words'

const ROOT = 'workspace:.'

/** A dependency matrix of one folder: the row uses the column. */
export function MatrixView({ revision }: { revision: string }) {
  const [params, change] = useAddress()
  const [classSet] = useClassSet()
  const parent = params.get('container') ?? ROOT
  const matrix = useArch(revision, ['matrix', parent, classSet], (project, snapshot, signal) => getMatrix(project, snapshot, parent, classSet, signal))
  const open = (key: string | null) => change({ container: key === ROOT ? null : key })
  return <div className="split"><div className="split-grid"><Tree revision={revision} /><section className="split-detail" aria-label="Comparison">
    <div className="controls"><ClassSetField /></div>
    {parent === ROOT ? null : <div className="row"><Button variant="quiet" onClick={() => open(null)}>Repository root</Button><strong>{label(parent)}</strong></div>}
    <ReadView query={matrix} loading="Loading the matrix…" errorTitle="The matrix could not be shown.">{value => value.children.length
      ? <Table value={value} onOpen={open} description={`${label(parent)}. The row uses the column. Numbers are imported names, ${classSetText(classSet)}.`} /> : <p>This folder has no parts to compare.</p>}</ReadView>
  </section></div></div>
}

function Table({ value, onOpen, description }: { value: Matrix; onOpen: (key: string) => void; description: string }) {
  const cells = useMemo(() => new Map(value.cells.map(cell => [`${cell.source}|${cell.target}`, cell])), [value])
  const cyclic = useMemo(() => new Set(value.cyclic_pairs.flatMap(([a, b]) => [`${a}|${b}`, `${b}|${a}`])), [value])
  return <>
    <div className="table-scroll" tabIndex={0} role="region" aria-label="Dependency matrix">
      <table className="matrix"><caption>{description}</caption>
        <thead><tr><th scope="col">Part</th>{value.children.map((child, index) => <th key={child.key} scope="col"><abbr title={label(child.key)}>{index + 1}</abbr></th>)}</tr></thead>
        <tbody>{value.children.map((row, index) => <tr key={row.key}>
          <th scope="row"><span className="matrix-name"><span className="muted">{index + 1}</span><NodeButton id={row.key}>{shortLabel(row.key)}</NodeButton>
            {row.kind === 'container' || row.kind === 'workspace' ? <button type="button" className="btn-quiet matrix-open" aria-label={`Compare inside ${shortLabel(row.key)}`} onClick={() => onOpen(row.key)}>Inside</button> : null}</span></th>
          {value.children.map(column => {
            const id = `${row.key}|${column.key}`
            const cell = cells.get(id)
            const both = cell && cyclic.has(id)
            return <td key={column.key} className={row.key === column.key ? 'is-self' : both ? 'is-mutual' : cell ? 'is-used' : undefined}>{cell ? <>{cell.count}{both ? <><span aria-hidden="true">⇄</span><span className="visually-hidden"> and back</span></> : null}</> : null}</td>
          })}</tr>)}</tbody></table></div>
    <p className="muted">{cyclic.size ? `⇄ marks ${plural(cyclic.size / 2, 'pair')} that use each other.` : 'No two parts here use each other.'}</p>
  </>
}
