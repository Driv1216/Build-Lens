import { useInfiniteQuery, useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'
import { keys } from '../../api/keys'
import { getCatalog, listEntities, type EntityFilters } from '../../api/semantic'
import { useProject } from '../../project/context'
import { Page } from '../../shell/Page'
import { Button, EmptyState } from '../../ui'
import { structureCoverage } from '../evidence/coverage'
import { StructureGaps } from '../evidence/StructureGaps'
import { useAddress } from '../evidence/useExhibit'
import { useLink } from '../evidence/useLink'
import '../evidence/evidence.css'
import { EntityList } from './EntityList'
import { EntityView } from './EntityView'
import './explore.css'

const FILTERS = ['q', 'kind', 'language', 'stored_coverage', 'context_coverage'] as const

/** The deterministic catalog: what the source declares, kept apart from what a model wrote. */
export function ExplorePage() {
  const { projectId, snapshotId } = useProject()
  const [params, change] = useAddress()
  const link = useLink()
  const selected = params.get('entity') ?? ''
  const filters: EntityFilters = Object.fromEntries(FILTERS.flatMap(name => params.get(name) ? [[name, params.get(name)]] : []))
  // The key holds the filters, so a page loaded for one filter can never join another list.
  const query = useInfiniteQuery({
    queryKey: keys.analysis(projectId, snapshotId, 'entities', filters), initialPageParam: 0,
    queryFn: ({ pageParam, signal }) => listEntities(projectId, snapshotId, filters, pageParam, signal),
    getNextPageParam: page => page.items.length && page.offset + page.items.length < page.total ? page.offset + page.items.length : undefined,
  })
  const catalog = useQuery({ queryKey: keys.stage(projectId, snapshotId, 'catalog'), queryFn: ({ signal }) => getCatalog(projectId, snapshotId, signal) })
  const structure = structureCoverage(catalog.data?.active_run?.coverage)
  const select = (key: string) => change({ entity: key, evidence: null })

  return <Page className="case" title="Browse code" description="Files, declarations and recognised patterns in this snapshot. Model interpretations are kept apart."
    actions={selected ? <><Link to={link('impact', { entity: selected })}>Analyse impact</Link><Link to={link('claims')}>Check a claim</Link></> : null}>
    <StructureGaps value={structure} effect="Missing relations in these files are unknown, not absent." />
    <div className="split"><div className={`split-grid${selected ? ' split-open' : ''}`}>
      <EntityList query={query} filters={filters} selected={selected} structure={structure} onSelect={select}
        onFilters={next => change(Object.fromEntries(FILTERS.map(name => [name, next[name] || null])), { replace: true })} />
      <section className="split-detail" aria-label="Selected entity">
        {selected ? <><Button className="split-back" variant="quiet" onClick={() => change({ entity: null, evidence: null })}>All entities</Button>
          <EntityView key={selected} entityKey={selected} onSelect={select} /></>
          : <EmptyState title="Choose an entity."><p>You see the facts read from its source, each with its evidence.</p></EmptyState>}
      </section>
    </div></div>
  </Page>
}
