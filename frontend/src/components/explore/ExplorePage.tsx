import { useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router'
import { ApiError } from '../../api/client'
import { latestSnapshot } from '../../api/snapshots'
import { getEntity, getEntry, listEntities, type Entry, type EntityDetail, type EntityFilters, type EntityPage } from '../../api/semantic'
import { usePageParams } from '../../project/context'
import { pageHref } from '../../routes'
import { Page } from '../../shell/Page'
import '../../legacy/explore.css'
import { EntityList } from './EntityList'
import { EntityTabs } from './EntityTabs'
import { SourceView } from './SourceView'

/** Read-only view over the deterministic catalog (Stage 13 Milestone B). */
export function ExplorePage() {
  const [params, setParams] = usePageParams()
  const projectId = params.get('project') ?? ''
  const snapshotParam = params.get('snapshot') ?? ''
  const entityKey = params.get('entity') ?? ''
  const [snapshotId, setSnapshotId] = useState(snapshotParam)
  const [filters, setFilters] = useState<EntityFilters>({})
  const [page, setPage] = useState<EntityPage | null>(null)
  const [detail, setDetail] = useState<EntityDetail | null>(null)
  const [entry, setEntry] = useState<Entry | null>(null)
  const [generation, setGeneration] = useState(0)
  const [error, setError] = useState<string | null>(null)
  const detailRequest = useRef<AbortController | null>(null)

  function update(next: Record<string, string>) {
    const value = new URLSearchParams(params)
    for (const [key, item] of Object.entries(next)) {
      if (item) value.set(key, item)
      else value.delete(key)
    }
    setParams(value)
  }

  useEffect(() => {
    if (!projectId) return
    if (snapshotParam) { setSnapshotId(snapshotParam); return }
    const controller = new AbortController()
    setSnapshotId('')
    void latestSnapshot(projectId, controller.signal)
      .then(value => { if (!controller.signal.aborted) setSnapshotId(value.id) })
      .catch(() => { if (!controller.signal.aborted) setSnapshotId('') })
    return () => controller.abort()
  }, [projectId, snapshotParam])

  useEffect(() => {
    if (!projectId || !snapshotId) return
    const controller = new AbortController()
    setPage(null); setError(null)
    void listEntities(projectId, snapshotId, filters, 0, controller.signal)
      .then(value => { if (!controller.signal.aborted) setPage(value) })
      .catch((reason: unknown) => { if (!controller.signal.aborted) setError(describe(reason)) })
    return () => controller.abort()
  }, [projectId, snapshotId, filters])

  useEffect(() => {
    detailRequest.current?.abort()
    setDetail(null)
    if (!projectId || !snapshotId || !entityKey) return
    const controller = new AbortController(); detailRequest.current = controller
    void getEntity(projectId, snapshotId, entityKey, controller.signal)
      .then(value => { if (!controller.signal.aborted) setDetail(value) })
      .catch((reason: unknown) => { if (!controller.signal.aborted) setError(describe(reason)) })
    return () => controller.abort()
  }, [projectId, snapshotId, entityKey])

  useEffect(() => {
    setEntry(null)
    if (!projectId || !snapshotId || !entityKey) return
    const controller = new AbortController()
    void getEntry(projectId, snapshotId, entityKey, controller.signal)
      .then(value => { if (!controller.signal.aborted) setEntry(value) })
      .catch(() => { if (!controller.signal.aborted) setEntry(null) })
    return () => controller.abort()
  }, [projectId, snapshotId, entityKey, generation])

  const cited = useMemo(() => {
    const lines = new Set<number>()
    for (const claim of entry?.interpretation?.claims ?? []) {
      for (const citation of claim.citations) {
        if (citation.kind === 'chunk' && citation.quote && citation.start_line) {
          const span = citation.quote.split(/\r\n|\r|\n/).length
          for (let line = citation.start_line; line < citation.start_line + span; line += 1) lines.add(line)
        }
      }
    }
    return lines
  }, [entry])

  async function more() {
    if (!page || !projectId || !snapshotId) return
    const next = await listEntities(projectId, snapshotId, filters, page.offset + page.items.length)
    setPage(current => current && current.run_id === next.run_id ? { ...next, items: [...current.items, ...next.items] } : current)
  }

  return <Page title="Entities" description="Files, declarations and recognised patterns in this snapshot, each cited to the rows it came from. Model interpretations are kept apart."
    actions={<><Link to={pageHref(projectId, 'impact', { snapshot: snapshotParam, entity: entityKey })}>Impact</Link><Link to={pageHref(projectId, 'claims', { snapshot: snapshotParam })}>Check a claim</Link></>}>
    {error && <p className="error" role="alert">{error}</p>}
    <div className="explore-grid">
      <EntityList page={page} filters={filters} selected={entityKey} onFilters={setFilters} onSelect={key => update({ entity: key })} onMore={() => void more()} />
      <SourceView detail={detail} cited={cited} />
      <EntityTabs detail={detail} entry={entry} projectId={projectId} snapshotId={snapshotId} onSelect={key => update({ entity: key })} onGenerated={() => setGeneration(x => x + 1)} />
    </div>
  </Page>
}

function describe(reason: unknown): string {
  if (reason instanceof ApiError && reason.code === 'SEMANTIC_CATALOG_REQUIRED') return 'No catalog yet: build it from Readiness.'
  if (reason instanceof ApiError && reason.code === 'SEMANTIC_CATALOG_STALE') return 'The catalog is stale: rebuild it from Readiness.'
  return reason instanceof Error ? reason.message : String(reason)
}
