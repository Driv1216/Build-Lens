import { NavLink, Outlet } from 'react-router'
import { useProject } from '../../project/context'
import { pageHref } from '../../routes'
import { Page } from '../../shell/Page'
import '../../legacy/lab.css'

export type LabScope = { projectId: string; snapshotId: string } | null

const SECTIONS = [
  ['lab', 'Overview'], ['lab/experiments', 'Experiments'], ['lab/probe', 'Probe'],
  ['lab/indexes', 'Indexes'], ['lab/runs', 'Benchmark runs'], ['lab/loaders', 'Loader safety'],
] as const

/** Framework comparisons over the snapshot on screen. Runs can be read without a snapshot. */
export function LabLayout() {
  const { projectId, snapshotId, pinned } = useProject()
  const scope: LabScope = snapshotId ? { projectId, snapshotId } : null
  return <Page title="Retrieval lab" description="LangChain and LlamaIndex pipelines run in supervised worker processes over this snapshot's evidence. By default nothing is downloaded and no provider is called.">
    <nav className="lab-nav" aria-label="Retrieval lab">
      {SECTIONS.map(([id, label]) => <NavLink key={id} end={id === 'lab'} to={pageHref(projectId, id, { snapshot: pinned ? snapshotId : undefined })}>{label}</NavLink>)}
    </nav>
    <Outlet context={scope} />
  </Page>
}
