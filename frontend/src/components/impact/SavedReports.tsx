import { useQuery } from '@tanstack/react-query'
import { listImpacts } from '../../api/impact'
import { useProject } from '../../project/context'
import { AsyncView, DataTable, Digest } from '../../ui'
import { sentence, when } from '../evidence/format'
import { savedReportsKey } from './savedKey'

const MODES: Record<string, string> = { entity: 'Part of the code', snapshots: 'Two snapshots', hypothesis: 'Assumed change', patch: 'Patch' }

export function SavedReports({ selected, onOpen }: { selected: string; onOpen: (digest: string) => void }) {
  const { projectId } = useProject()
  const saved = useQuery({ queryKey: savedReportsKey(projectId), queryFn: ({ signal }) => listImpacts(projectId, signal) })
  return <AsyncView query={saved} loading="Loading kept reports…" errorTitle="The kept reports could not be read."
    empty={{ when: value => !value.items.length, view: <p className="muted">No report has been kept in this project.</p> }}>{value =>
      <DataTable caption="Kept reports" tall empty="No report has been kept." selectedKey={selected} rows={value.items} rowKey={item => item.result_digest} columns={[
        { id: 'made', header: 'Made', cell: item => <button type="button" className="text-button" onClick={() => onOpen(item.result_digest)}>{when(item.created_at)}</button>, sortValue: item => item.created_at },
        { id: 'mode', header: 'Started from', cell: item => MODES[item.mode] ?? sentence(item.mode), sortValue: item => item.mode },
        { id: 'status', header: 'Result', cell: item => sentence(item.status), sortValue: item => item.status },
        { id: 'digest', header: 'Report', cell: item => <Digest value={item.result_digest} label="report digest" /> },
      ]} />}</AsyncView>
}
