import { Link } from 'react-router'
import { useProject } from '../../project/context'
import { EmptyState, ErrorNotice, Loading } from '../../ui'
import { useLink } from '../evidence/useLink'

/** Why this part of the lab cannot run yet. Renders nothing once a snapshot is on screen. */
export function SnapshotNotice({ children }: { children: string }) {
  const { status, error, retry } = useProject()
  const link = useLink()
  if (status === 'ready') return null
  if (status === 'loading') return <Loading>Loading the snapshot…</Loading>
  if (status === 'error') return <ErrorNotice error={error} title="The snapshot could not be read." onRetry={retry} />
  return <EmptyState title="This project has no snapshot yet." action={<Link to={link('home')}>Take a snapshot from Readiness</Link>}><p>{children}</p></EmptyState>
}
