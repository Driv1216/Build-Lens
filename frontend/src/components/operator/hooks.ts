import { useMutation, useQuery, useQueryClient, type QueryKey } from '@tanstack/react-query'
import { keys } from '../../api/keys'
import { useProject } from '../../project/context'

export function useOperatorLoad<T>(key: QueryKey, load: (signal: AbortSignal) => Promise<T>, enabled = true) {
  const { projectId } = useProject()
  const query = useQuery({ enabled, queryKey: keys.paired(projectId, ...key), queryFn: ({ signal }) => load(signal) })
  return { data: query.data, error: query.error, loading: query.isPending, refreshing: query.isFetching, reload: () => { void query.refetch() } }
}

/** Related forms share a busy state. A refused or interrupted write also refreshes the record. */
export function useAction(area?: string) {
  const { projectId } = useProject()
  const client = useQueryClient()
  const mutation = useMutation({
    mutationFn: (work: () => Promise<unknown>) => work(),
    onSettled: () => area ? client.invalidateQueries({ queryKey: keys.paired(projectId, area) }) : undefined,
  })
  async function run<T>(work: () => Promise<T>): Promise<T | undefined> {
    try { return await mutation.mutateAsync(work) as T }
    catch { return undefined }
  }
  return { busy: mutation.isPending, error: mutation.error, run, clear: mutation.reset }
}

export function shortDigest(value: string | null | undefined): string {
  return value ? value.slice(0, 12) + '…' : '—'
}
