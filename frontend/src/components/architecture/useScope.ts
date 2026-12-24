import { useQuery } from '@tanstack/react-query'
import type { ClassSet } from '../../api/architecture'
import { keys } from '../../api/keys'
import { useProject } from '../../project/context'
import { useAddress } from '../evidence/useExhibit'
import { CLASS_SETS } from './words'

/** One architecture read. The run is part of the key, so a rebuild never mixes with older rows. */
export function useArch<T>(revision: string, key: unknown[], load: (project: string, snapshot: string, signal: AbortSignal) => Promise<T>, enabled = true) {
  const { projectId, snapshotId } = useProject()
  return useQuery({ queryKey: keys.analysis(projectId, snapshotId, 'architecture', revision, ...key), enabled, queryFn: ({ signal }) => load(projectId, snapshotId, signal) })
}

export function useSelection(): { node: string; select: (key: string | null) => void } {
  const [params, change] = useAddress()
  return { node: params.get('node') ?? '', select: key => change({ node: key, evidence: null, tab: null, to: null, reach: null }) }
}

export function useClassSet(): [ClassSet, (value: string) => void] {
  const [params, change] = useAddress()
  const value = CLASS_SETS.find(item => item.value === params.get('set'))?.value ?? 'S2'
  return [value, next => change({ set: next === 'S2' ? null : next }, { replace: true })]
}
