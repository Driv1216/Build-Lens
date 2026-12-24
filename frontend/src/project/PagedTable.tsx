import { useState } from 'react'
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { http, withQuery } from '../api/http'
import { AsyncView, Button, DataTable, type Column } from '../ui'

export type OffsetPage<T> = { items: T[]; total: number; limit: number; offset: number }

/** One offset-paged list of the API. Mount it with a `key` that names its full scope. */
export function PagedTable<T>({ queryKey, path, caption, noun, columns, rowKey, empty, limit = 50 }: {
  queryKey: readonly unknown[]; path: string; caption: string
  /** Plural, for the range line. */
  noun: string; columns: Column<T>[]; rowKey: (row: T) => string; empty: string; limit?: number
}) {
  const [offset, setOffset] = useState(0)
  const query = useQuery({
    queryKey: [...queryKey, offset], placeholderData: keepPreviousData,
    queryFn: ({ signal }) => http.get<OffsetPage<T>>(withQuery(path, { limit, offset }), { signal }),
  })
  return <AsyncView query={query} loading={`Loading ${noun}…`}>{page => <div>
    <DataTable caption={caption} columns={columns} rows={page.items} rowKey={rowKey} empty={empty} />
    <nav className="pager" aria-label={`${caption} pages`}>
      <span className="numeric muted">{page.total ? `${(page.offset + 1).toLocaleString()}–${(page.offset + page.items.length).toLocaleString()} of ${page.total.toLocaleString()} ${noun}` : `0 ${noun}`}</span>
      {page.total > page.limit ? <>
        <Button disabled={!page.offset} busy={query.isPlaceholderData} onClick={() => setOffset(Math.max(0, page.offset - page.limit))}>Previous</Button>
        <Button disabled={page.offset + page.limit >= page.total} busy={query.isPlaceholderData} onClick={() => setOffset(page.offset + page.limit)}>Next</Button></> : null}
    </nav></div>}
  </AsyncView>
}
