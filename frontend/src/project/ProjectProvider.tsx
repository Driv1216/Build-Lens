import { useEffect, useState, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useNavigate, useLocation, useSearchParams } from 'react-router'
import { ApiError } from '../api/http'
import { keys } from '../api/keys'
import { listProjects } from '../api/projects'
import { getSnapshot, latestSnapshot, type Snapshot } from '../api/snapshots'
import { rememberProject } from '../shell/storage'
import { ProjectContext, type ProjectScope } from './context'

const isMissing = (error: unknown) => error instanceof ApiError && error.code === 'SNAPSHOT_NOT_FOUND'

/** Resolves the project and snapshot of an address once, for the shell and every page inside it. */
export function ProjectProvider({ projectId, children }: { projectId: string; children: ReactNode }) {
  const [params, setParams] = useSearchParams()
  const navigate = useNavigate()
  const { pathname } = useLocation()
  const pin = params.get('snapshot')
  const projects = useQuery({ queryKey: keys.projects, queryFn: ({ signal }) => listProjects(signal) })
  const latest = useQuery({
    queryKey: keys.latestSnapshot(projectId), refetchOnWindowFocus: true,
    queryFn: async ({ signal }): Promise<Snapshot | null> => {
      try { return await latestSnapshot(projectId, signal) }
      catch (reason) { if (isMissing(reason)) return null; throw reason }
    },
  })
  // "Latest" means the latest when the project was opened. A later one is offered, not swapped in.
  const [adopted, setAdopted] = useState<Snapshot | null>(null)
  if (latest.data && !adopted) setAdopted(latest.data)
  const pinnedElsewhere = Boolean(pin) && pin !== latest.data?.id && pin !== adopted?.id
  const pinnedSnapshot = useQuery({
    queryKey: keys.snapshot(projectId, pin ?? ''), enabled: pinnedElsewhere, staleTime: Infinity,
    queryFn: ({ signal }) => getSnapshot(projectId, pin ?? '', signal),
  })

  useEffect(() => { if (projects.data?.some(item => item.id === projectId)) rememberProject(projectId) }, [projects.data, projectId])

  const choose = (snapshot: string | null) => {
    if (snapshot === null && latest.data) setAdopted(latest.data)
    const next = new URLSearchParams(params)
    if (snapshot) next.set('snapshot', snapshot)
    else next.delete('snapshot')
    // Selections inside a page belong to the snapshot they were made in.
    for (const key of ['step', 'node', 'container']) next.delete(key)
    setParams(next)
  }
  const adopt = (snapshot: Snapshot) => {
    setAdopted(snapshot)
    if (pin) void navigate(pathname)
  }

  const current = !pin ? adopted
    : pin === latest.data?.id ? latest.data : pin === adopted?.id ? adopted : pinnedSnapshot.data ?? null
  const failed = pinnedElsewhere ? pinnedSnapshot.error : latest.error
  const status: ProjectScope['status'] = current || (pin && !failed) ? 'ready'
    : failed ? 'error' : latest.data === null ? 'none' : 'loading'
  const value: ProjectScope = {
    projectId, projects: projects.data ?? [],
    project: projects.data?.find(item => item.id === projectId) ?? null,
    snapshotId: pin ?? current?.id ?? '', snapshot: current, pinned: Boolean(pin),
    latest: latest.data ?? null, status, error: status === 'error' ? failed : null,
    retry: () => { void (pinnedElsewhere ? pinnedSnapshot.refetch() : latest.refetch()) },
    newer: !pin && current && latest.data && latest.data.sequence > current.sequence ? latest.data : null,
    choose, adopt,
  }
  return <ProjectContext value={value}>{children}</ProjectContext>
}
