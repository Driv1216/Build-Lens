import { useEffect, useState } from 'react'
import { Link } from 'react-router'
import { getArchitecture, type ArchitectureStatus, type ClassSet } from '../../api/architecture'
import { latestSnapshot } from '../../api/snapshots'
import { usePageParams } from '../../project/context'
import { pageHref } from '../../routes'
import { Page } from '../../shell/Page'
import '../../legacy/architecture.css'
import { HierarchyTree } from './HierarchyTree'
import { Inspector } from './Inspector'
import { ApiView } from './ApiView'
import { DatabaseView, FrontendView, IntegrationsView, SubsystemsView } from './StructureViews'
import { CyclesView, DiagnosticsView, MatrixView, NeighbourhoodView, OverviewView } from './Views'
import { describe, label } from './format'

const VIEWS = ['overview', 'modules', 'api', 'integrations', 'database', 'frontend', 'subsystems', 'cycles', 'diagnostics'] as const
type View = (typeof VIEWS)[number]
const CLASS_SETS: { value: ClassSet; text: string }[] = [
  { value: 'S0', text: 'S0 · unconditional only' },
  { value: 'S1', text: 'S1 · + presumed unconditional' },
  { value: 'S2', text: 'S2 · + conditional and elidable (default)' },
  { value: 'S3', text: 'S3 · + type level' },
  { value: 'S4', text: 'S4 · + deferred' },
]

/** Stage 14 architecture workspace: verified, evidence-backed, read-only. */
export function ArchitecturePage() {
  const [params, setParams] = usePageParams()
  const projectId = params.get('project') ?? ''
  const snapshotParam = params.get('snapshot') ?? ''
  const view = (VIEWS as readonly string[]).includes(params.get('view') ?? '') ? (params.get('view') as View) : 'overview'
  const node = params.get('node') ?? ''
  const container = params.get('container') ?? 'workspace:.'
  const classSet = (params.get('set') as ClassSet | null) ?? 'S2'
  const [snapshotId, setSnapshotId] = useState(snapshotParam)
  const [status, setStatus] = useState<ArchitectureStatus | null>(null)
  const [error, setError] = useState<string | null>(null)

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
    setStatus(null); setError(null)
    if (!projectId || !snapshotId) return
    const controller = new AbortController()
    void getArchitecture(projectId, snapshotId, controller.signal)
      .then(value => { if (!controller.signal.aborted) setStatus(value) })
      .catch((reason: unknown) => { if (!controller.signal.aborted) setError(describe(reason)) })
    return () => controller.abort()
  }, [projectId, snapshotId])

  const revision = status?.active_run?.run_id ?? ''
  const ready = status?.freshness === 'fresh'
  const scope = { projectId, snapshotId, revision }
  const select = (key: string) => update({ node: key })

  return <Page title="Architecture" description="Modules, dependencies and API connections projected from the catalog. Derived, inferred and unknown parts are labelled."
    actions={<><Link to={pageHref(projectId, 'impact', { snapshot: snapshotParam })}>Impact</Link><Link to={pageHref(projectId, 'claims', { snapshot: snapshotParam })}>Check a claim</Link></>}>
    <div className="lab-scope">
      <label>Class set
        <select aria-label="Import class set" value={classSet} onChange={event => update({ set: event.target.value })}>
          {CLASS_SETS.map(item => <option key={item.value} value={item.value}>{item.text}</option>)}
        </select>
      </label>
    </div>
    {error && <p className="error" role="alert">{error}</p>}
    {status && !ready && <p className="error" role="alert">{status.freshness === 'none'
      ? `No architecture model for this snapshot. ${status.catalog_ready ? 'Build it from Readiness.' : 'Build the semantic catalog first, then the architecture model.'}`
      : `The architecture model is stale (${status.freshness_reasons.join(', ')}). Rebuild it from Readiness.`}</p>}
    {ready && <>
      <nav className="tabs arch-views" role="tablist">{VIEWS.map(item => <button key={item} role="tab" aria-selected={view === item} className={view === item ? 'active' : ''} onClick={() => update({ view: item })}>{item}</button>)}</nav>
      <div className="explore-grid">
        <HierarchyTree {...scope} selected={node} onSelect={select} />
        <section className="explore-column arch-main" aria-label={`${view} view`}>
          {view === 'overview' && <OverviewView {...scope} />}
          {view === 'modules' && <>
            <p className="note breadcrumbs">Matrix of <code>{label(container) || '(repository root)'}</code> {container !== 'workspace:.' && <button className="link-button" onClick={() => update({ container: '' })}>back to root</button>}</p>
            <MatrixView {...scope} parent={container} classSet={classSet} onSelect={select} onOpen={key => update({ container: key })} />
            {node.startsWith('module:') && <NeighbourhoodView {...scope} node={node} classSet={classSet} onSelect={select} />}
          </>}
          {view === 'api' && <ApiView {...scope} onSelect={select} />}
          {view === 'integrations' && <IntegrationsView {...scope} onSelect={select} />}
          {view === 'database' && <DatabaseView {...scope} onSelect={select} />}
          {view === 'frontend' && <FrontendView {...scope} onSelect={select} />}
          {view === 'subsystems' && <SubsystemsView {...scope} onSelect={select} />}
          {view === 'cycles' && <CyclesView {...scope} onSelect={select} />}
          {view === 'diagnostics' && <DiagnosticsView {...scope} onSelect={select} />}
        </section>
        <Inspector {...scope} node={node} classSet={classSet} onSelect={select} />
      </div>
    </>}
  </Page>
}
