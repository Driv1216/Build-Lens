import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'
import { getArchitecture } from '../../api/architecture'
import { keys } from '../../api/keys'
import { useProject } from '../../project/context'
import { Page } from '../../shell/Page'
import { Button, Tabs } from '../../ui'
import { CodeList } from '../evidence/Codes'
import { structureCoverage } from '../evidence/coverage'
import { NeedsBuild, ReadView } from '../evidence/ReadView'
import { StructureGaps } from '../evidence/StructureGaps'
import { useAddress } from '../evidence/useExhibit'
import { useLink } from '../evidence/useLink'
import '../evidence/evidence.css'
import { ApiView } from './ApiView'
import './architecture.css'
import { CyclesView, FindingsView, OverviewView } from './GraphViews'
import { MatrixView } from './Matrix'
import { NodeView } from './NodeView'
import { RulesView } from './Rules'
import { DatabaseView, GroupsView, PackagesView, RoutesView } from './StructureViews'
import { Tree } from './Tree'
import { useSelection } from './useScope'

const VIEWS = [
  { id: 'overview', label: 'Overview', View: OverviewView }, { id: 'modules', label: 'Modules', View: MatrixView },
  { id: 'api', label: 'API', View: ApiView }, { id: 'integrations', label: 'Packages', View: PackagesView },
  { id: 'database', label: 'Database', View: DatabaseView }, { id: 'frontend', label: 'Browser routes', View: RoutesView },
  { id: 'subsystems', label: 'Groups', View: GroupsView }, { id: 'rules', label: 'Rules', View: RulesView },
  { id: 'cycles', label: 'Cycles', View: CyclesView }, { id: 'diagnostics', label: 'Findings', View: FindingsView },
]

/** The verified architecture model: what imports what, and what could not be determined. */
export function ArchitecturePage() {
  const { projectId, snapshotId } = useProject()
  const [params] = useAddress()
  const { node, select } = useSelection()
  const link = useLink()
  const status = useQuery({ queryKey: keys.stage(projectId, snapshotId, 'architecture'), queryFn: ({ signal }) => getArchitecture(projectId, snapshotId, signal) })
  const view = VIEWS.find(item => item.id === params.get('view')) ?? VIEWS[0]
  return <Page className="case" title="Architecture" description="What depends on what in this snapshot, read from imports, routes and models. Unresolved parts stay visible."
    actions={<><Link to={link('impact')}>Analyse impact</Link><Link to={link('claims')}>Check a claim</Link></>}>
    <ReadView query={status} loading="Checking the architecture model…" errorTitle="The architecture model could not be read.">{value => {
      if (value.freshness !== 'fresh') {
        const stale = value.freshness === 'stale'
        return <NeedsBuild stale={stale} title={stale ? 'The architecture model is out of date.' : 'No architecture model exists for this snapshot.'}>
          {stale ? <CodeList codes={value.freshness_reasons} /> : <p>{value.catalog_ready ? 'The catalog it needs is ready.' : 'The catalog comes first.'}</p>}</NeedsBuild>
      }
      const revision = value.active_run?.run_id ?? ''
      return <div className="stack">
        <StructureGaps value={structureCoverage(value.active_run?.coverage)} effect="Their dependencies are unknown, not absent." />
        {node ? <div className="split"><div className="split-grid split-open">
          <Tree revision={revision} />
          <section className="split-detail" aria-label="Selected part">
            <Button className="arch-back" variant="quiet" onClick={() => select(null)}>Back to {view.label}</Button>
            <NodeView key={node} node={node} revision={revision} />
          </section></div></div>
          : <Tabs label="Architecture" param="view" tabs={VIEWS.map(({ id, label, View }) => ({ id, label, content: () => <><h2 className="visually-hidden">{label}</h2><View revision={revision} /></> }))} />}
      </div>
    }}</ReadView>
  </Page>
}
