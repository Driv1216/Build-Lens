import { createContext, useContext, useMemo } from 'react'
import { useLocation, useNavigate, useSearchParams, type NavigateOptions } from 'react-router'
import type { Project } from '../api/projects'
import type { Snapshot } from '../api/snapshots'
import { pageHref, pageOf } from '../routes'

export type ProjectScope = {
  projectId: string
  /** Null while the list loads or when the ID is not registered. */
  project: Project | null
  projects: Project[]
  /** The snapshot every page on screen reads. Empty until one exists. */
  snapshotId: string
  snapshot: Snapshot | null
  /** True when the address names the snapshot. False means "latest". */
  pinned: boolean
  latest: Snapshot | null
  status: 'loading' | 'none' | 'error' | 'ready'
  error: unknown
  retry: () => void
  /** A later snapshot than the one on screen. The page never switches by itself. */
  newer: Snapshot | null
  /** Pin a snapshot in the address, or pass null to follow the latest. */
  choose: (snapshot: string | null) => void
  /** Show the newest snapshot without pinning it. */
  adopt: (snapshot: Snapshot) => void
}

export const ProjectContext = createContext<ProjectScope | null>(null)

export function useProject(): ProjectScope {
  const value = useContext(ProjectContext)
  if (!value) throw new Error('useProject needs a project address')
  return value
}

type Next = URLSearchParams | Record<string, string> | ((previous: URLSearchParams) => URLSearchParams)

/**
 * `useSearchParams` for pages written when the project was a query parameter. Reading gives the
 * project from the path and the snapshot on screen. Writing a different project moves to it, and
 * the snapshot is only written to the address when it differs from the one on screen.
 * New pages use `useProject()` for scope and `useSearchParams()` for their own state.
 */
export function usePageParams(): [URLSearchParams, (next: Next, options?: NavigateOptions) => void] {
  const [raw, setRaw] = useSearchParams()
  const scope = useContext(ProjectContext)
  const navigate = useNavigate()
  const { pathname } = useLocation()
  const params = useMemo(() => {
    if (!scope) return raw
    const merged = new URLSearchParams(raw)
    merged.set('project', scope.projectId)
    if (scope.snapshotId) merged.set('snapshot', scope.snapshotId)
    return merged
  }, [raw, scope])
  if (!scope) return [raw, setRaw]
  const set = (next: Next, options?: NavigateOptions) => {
    const value = new URLSearchParams(typeof next === 'function' ? next(params) : next)
    const project = value.get('project') || scope.projectId
    value.delete('project')
    if (project !== scope.projectId) {
      value.delete('snapshot')
      void navigate(pageHref(project, pageOf(pathname) ?? 'home', Object.fromEntries(value)), options)
      return
    }
    if (!scope.pinned && value.get('snapshot') === scope.snapshotId) value.delete('snapshot')
    else if (scope.pinned && !value.get('snapshot')) value.set('snapshot', scope.snapshotId)
    for (const [key, item] of [...value]) if (!item) value.delete(key)
    setRaw(value, options)
  }
  return [params, set]
}
