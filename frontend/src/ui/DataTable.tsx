import { useMemo, useState, type ReactNode } from 'react'

export type Column<Row> = {
  id: string
  header: string
  cell: (row: Row) => ReactNode
  /** Makes the column sortable. Missing values (null) always sort last. */
  sortValue?: (row: Row) => string | number | null
  numeric?: boolean
}
type Sort = { id: string; descending: boolean } | null

/** A captioned table with its own scroll area, sticky head and keyboard sorting. */
export function DataTable<Row>({ caption, columns, rows, rowKey, empty, selectedKey, tall = false, initialSort = null }: {
  caption: string; columns: Column<Row>[]; rows: readonly Row[]; rowKey: (row: Row) => string
  empty: string; selectedKey?: string; tall?: boolean; initialSort?: Sort
}) {
  const [sort, setSort] = useState<Sort>(initialSort)
  const ordered = useMemo(() => {
    const value = columns.find(column => column.id === sort?.id)?.sortValue
    if (!sort || !value) return rows
    return [...rows].sort((left, right) => {
      const [a, b] = [value(left), value(right)]
      if (a === null || b === null) return a === b ? 0 : a === null ? 1 : -1
      const order = typeof a === 'number' && typeof b === 'number' ? a - b : String(a).localeCompare(String(b))
      return sort.descending ? -order : order
    })
  }, [rows, columns, sort])
  return <div className={`table-scroll${tall ? ' table-scroll-tall' : ''}`} tabIndex={0} role="region" aria-label={caption}>
    <table className="data-table">
      <caption>{caption}</caption>
      <thead><tr>{columns.map(column => {
        const active = sort?.id === column.id
        const direction = active ? (sort.descending ? 'descending' : 'ascending') : 'none'
        return <th key={column.id} scope="col" className={column.numeric ? 'numeric' : undefined}
          aria-sort={column.sortValue ? direction : undefined}>
          {column.sortValue ? <button type="button" className="sort"
            onClick={() => setSort({ id: column.id, descending: active ? !sort.descending : false })}>
            {column.header}<span className="sort-mark" aria-hidden="true">{!active ? '↕' : sort.descending ? '↓' : '↑'}</span></button> : column.header}
        </th>
      })}</tr></thead>
      <tbody>
        {ordered.length === 0 ? <tr><td colSpan={columns.length} className="muted">{empty}</td></tr> : null}
        {ordered.map(row => {
          const key = rowKey(row)
          return <tr key={key} aria-selected={selectedKey === undefined ? undefined : selectedKey === key}>
            {columns.map(column => <td key={column.id} className={column.numeric ? 'numeric' : undefined}>{column.cell(row)}</td>)}
          </tr>
        })}
      </tbody>
    </table>
  </div>
}
