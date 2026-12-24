import { useState, type FormEvent } from 'react'
import type { UseInfiniteQueryResult, InfiniteData } from '@tanstack/react-query'
import type { Entity, EntityFilters, EntityPage } from '../../api/semantic'
import { useProject } from '../../project/context'
import { Button, EmptyState, ErrorNotice, Loading, SelectField, StatusWord, TextField } from '../../ui'
import { Disclosure } from '../evidence/Codes'
import { plural, sentence, words } from '../evidence/format'
import { ReadError } from '../evidence/ReadView'
import { hasStructureGaps, type StructureCoverage } from '../evidence/coverage'
import { visible } from '../evidence/visible'
import { kindWord } from './kinds'

const KINDS = ['file', 'symbol', 'component', 'hook', 'api_endpoint', 'db_table']
const STORED = ['complete', 'incomplete', 'unavailable', 'coordinate_mismatch']
const CONTEXT = ['full', 'outline', 'not_eligible']

export function EntityList({ query, filters, selected, structure, onFilters, onSelect }: {
  query: UseInfiniteQueryResult<InfiniteData<EntityPage>>
  filters: EntityFilters; selected: string; structure: StructureCoverage | null
  onFilters: (value: EntityFilters) => void; onSelect: (key: string) => void
}) {
  const { snapshot } = useProject()
  const [text, setText] = useState(filters.q ?? '')
  function submit(event: FormEvent) { event.preventDefault(); onFilters({ ...filters, q: text.trim() }) }
  const languages = [...new Set([...Object.keys(snapshot?.summary.language_counts ?? {}).sort(), ...(filters.language ? [filters.language] : [])])]
  const pages = query.data?.pages ?? []
  const items = pages.flatMap(page => page.items)
  const total = pages.at(-1)?.total ?? 0
  const replaced = pages.some(page => page.run_id !== pages[0].run_id)
  const narrowed = Object.values(filters).some(Boolean)
  const more = [filters.language, filters.stored_coverage, filters.context_coverage].filter(Boolean).length
  const groups = new Map<string, Entity[]>()
  for (const item of items) groups.set(item.locator, [...(groups.get(item.locator) ?? []), item])

  return <section className="split-list" aria-label="Entities">
    <form className="filters" role="search" onSubmit={submit}>
      <div className="search-line">
        <TextField label="Name or path" value={text} maxLength={200} onChange={event => setText(event.target.value)} />
        <Button type="submit">Find</Button>
      </div>
      <SelectField label="Kind" value={filters.kind ?? ''} onChange={event => onFilters({ ...filters, kind: event.target.value })}>
        <option value="">Every kind</option>{KINDS.map(value => <option key={value} value={value}>{sentence(value)}</option>)}
      </SelectField>
      <Disclosure label={more ? `More filters, ${more} set` : 'More filters'} open={more > 0}>
        <SelectField label="Language" value={filters.language ?? ''} onChange={event => onFilters({ ...filters, language: event.target.value })}>
          <option value="">Every language</option>{languages.map(value => <option key={value} value={value}>{value}</option>)}
        </SelectField>
        <SelectField label="Stored source" value={filters.stored_coverage ?? ''} onChange={event => onFilters({ ...filters, stored_coverage: event.target.value })}>
          <option value="">Any</option>{STORED.map(value => <option key={value} value={value}>{sentence(value)}</option>)}
        </SelectField>
        <SelectField label="Context for a model" value={filters.context_coverage ?? ''} onChange={event => onFilters({ ...filters, context_coverage: event.target.value })}>
          <option value="">Any</option>{CONTEXT.map(value => <option key={value} value={value}>{sentence(value)}</option>)}
        </SelectField>
      </Disclosure>
    </form>
    {query.data === undefined && query.error ? <ReadError error={query.error} title="The entities could not be read." onRetry={() => void query.refetch()} /> : null}
    {query.data === undefined && !query.error ? <Loading>Loading entities…</Loading> : null}
    {replaced ? <div className="notice notice-warn"><p>The catalog was rebuilt while this list was loading.</p><Button onClick={() => void query.refetch()}>Reload the list</Button></div> : null}
    {query.data && !items.length ? <EmptyState title={narrowed ? 'Nothing matches these filters.' : 'The catalog has no entities.'}
      action={narrowed ? <Button onClick={() => { setText(''); onFilters({}) }}>Clear filters</Button> : null}>
      {hasStructureGaps(structure) ? <p>Some files were not fully read, so this does not show that nothing exists.</p> : null}
    </EmptyState> : null}
    {items.length ? <>
      <p className="muted" role="status">{items.length < total ? `${items.length.toLocaleString()} of ${plural(total, 'entity', 'entities')}` : plural(total, 'entity', 'entities')}</p>
      <div className="split-scroll" tabIndex={0} role="region" aria-label="Entity list">
        <ul className="pick-list">{[...groups].map(([locator, members]) => <li key={locator} className="pick-group">
          <code>{visible(locator)}</code>
          <ul>{members.map(item => <li key={item.entity_key}>
            <button type="button" className="pick" style={{ paddingInlineStart: `${.5 + indent(item) * .75}rem` }} aria-current={item.entity_key === selected} onClick={() => onSelect(item.entity_key)}>
              <span>{item.kind === 'file' ? 'Whole file' : visible(item.name)}</span>{' '}
              {item.kind === 'file' ? null : <span className="pick-kind">{kindWord(item)}</span>}
              {item.stored_coverage === 'complete' ? null : <StatusWord tone="warn">{words(item.stored_coverage)}</StatusWord>}
              {item.interpretation_state && item.interpretation_state !== 'absent' ? <span className="pick-kind">interpretation{item.interpretation_state === 'stale' ? ', out of date' : ''}</span> : null}
            </button>
          </li>)}</ul>
        </li>)}</ul>
        {query.isFetchNextPageError ? <ErrorNotice error={query.error} title="The next entities could not be read." onRetry={() => void query.fetchNextPage()} /> : null}
        {query.hasNextPage && !query.isFetchNextPageError ? <Button variant="quiet" busy={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>Load more</Button> : null}
      </div>
    </> : null}
  </section>
}

function indent(item: Entity): number {
  if (item.kind === 'file') return 0
  return 1 + Math.min(4, (item.qualified_name ?? '').split('.').length - 1)
}
