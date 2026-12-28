import { useProject } from '../../project/context'
import { pageHref, type LinkQuery, type PageId } from '../../routes'

/** Links that stay on the snapshot being read: it is written only when the address pins it. */
export function useLink(): (page: PageId | `lab/${string}` | `chat/${string}`, query?: LinkQuery) => string {
  const { projectId, snapshotId, pinned } = useProject()
  return (page, query = {}) => pageHref(projectId, page, { snapshot: pinned ? snapshotId : null, ...query })
}
