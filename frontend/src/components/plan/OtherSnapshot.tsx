import { useProject } from '../../project/context'
import { Button } from '../../ui'

/** Evidence belongs to the snapshot the plan was made for, whatever the page is set to. */
export function OtherSnapshot({ id }: { id: string }) {
  const { snapshotId, latest, choose } = useProject()
  if (!snapshotId || id === snapshotId) return null
  return <div className="notice"><p className="notice-title">This plan was made for another snapshot.</p>
    <p>Its evidence and line numbers belong to that one, not to {snapshotId === latest?.id ? 'the latest snapshot' : 'the snapshot you chose'}.</p>
    <div className="row"><Button onClick={() => choose(id)}>Show that snapshot</Button></div></div>
}
