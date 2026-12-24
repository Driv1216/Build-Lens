import { useQuery } from '@tanstack/react-query'
import { listWorkflows, type Workflow } from '../../api/runtime'
import { keys } from '../../api/keys'

export const workflowKey = (project: string, ...rest: readonly unknown[]) => keys.paired(project, 'workflows', ...rest)
export const unfinishedWorkflow = (item: Workflow) => item.status !== 'complete' && item.status !== 'cancelled'

/** Workflows over one investigation or one verification session, newest first as the server lists them. */
export function useWorkflows(project: string, nativeRun: string, verification: string | null, enabled = true) {
  return useQuery({
    queryKey: workflowKey(project, 'list'), enabled, queryFn: ({ signal }) => listWorkflows(project, signal),
    select: items => items.filter(item => item.spec.native_run === nativeRun && item.spec.verification === verification),
  })
}
