import { useQuery } from '@tanstack/react-query'
import { getPlanHistory } from '../../api/planning'
import { useProject } from '../../project/context'
import { Button, ErrorNotice, SelectField } from '../../ui'
import { when } from '../evidence/format'
import { planKey } from './planKeys'

/** The working draft and every published revision. It appears once there is something to choose. */
export function RevisionPicker({ plan, revision, onRevision }: { plan: string; revision: string; onRevision: (revision: string | null) => void }) {
  const { projectId } = useProject()
  const history = useQuery({ queryKey: planKey(projectId, plan, 'revisions'), queryFn: ({ signal }) => getPlanHistory(projectId, plan, signal) })
  if (!history.data) return history.error ? <ErrorNotice error={history.error} title="The revisions could not be read." onRetry={() => void history.refetch()} /> : null
  if (!history.data.length) return null
  const known = !revision || history.data.some(item => item.id === revision)
  return <div className="controls"><SelectField label="Showing" className="wide" value={revision} onChange={event => onRevision(event.target.value || null)}>
    <option value="">Working draft</option>
    {known ? null : <option value={revision}>An older revision</option>}
    {history.data.map((item, index) => <option key={item.id} value={item.id}>Revision of {when(item.created_at)}{index === 0 ? ' (latest)' : ''} · {item.digest.slice(0, 8)}</option>)}
  </SelectField>{revision && history.data[0].id !== revision ? <Button variant="quiet" onClick={() => onRevision(history.data[0].id)}>Show the latest</Button> : null}</div>
}
