import { useProject } from '../../project/context'
import { pageHref, type LinkQuery } from '../../routes'

export function useLabLink(): (section: '' | 'experiments' | 'probe' | 'indexes' | 'runs' | 'loaders', query?: LinkQuery) => string {
  const { projectId, snapshotId, pinned } = useProject()
  return (section, query = {}) => pageHref(projectId, section ? `lab/${section}` : 'lab', { snapshot: pinned ? snapshotId : null, ...query })
}
