import { useQuery } from '@tanstack/react-query'
import { getBuildPart, getRun, postBuildPart, type NextActions, type ObligationView, type OperatorSession, type RunView, type VerificationSummary } from '../../api/build'
import { keys } from '../../api/keys'
import { useCursorList, useWrite } from '../operator/paired'

export const runKey = (project: string, run: string, ...rest: readonly unknown[]) => keys.paired(project, 'build', run, ...rest)

export const useRun = ({ project }: OperatorSession, run: string) =>
  useQuery({ queryKey: runKey(project, run, 'state'), queryFn: ({ signal }) => getRun(project, run, signal) })
export const useNextActions = ({ project }: OperatorSession, run: string) =>
  useQuery({ queryKey: runKey(project, run, 'next'), queryFn: ({ signal }) => getBuildPart<NextActions>(project, run, 'next-actions', signal) })
export const useObligations = ({ project }: OperatorSession, run: string) =>
  useQuery({ queryKey: runKey(project, run, 'obligations'), queryFn: ({ signal }) => getBuildPart<ObligationView>(project, run, 'obligations', signal) })
export const useVerifications = ({ project }: OperatorSession, run: string) =>
  useCursorList<VerificationSummary>(runKey(project, run, 'verifications'), (cursor, signal) =>
    getBuildPart(project, run, 'verifications', signal, { cursor, limit: 20 }))

/** One step of the Build, bound to the generation on screen. The page keeps its content while it reloads. */
export function useRunStep(session: OperatorSession, view: RunView) {
  const { run } = view.state.grant
  return useWrite(({ path, details }: { path: string; details?: Record<string, unknown> }) =>
    postBuildPart(session, run, path, { generation: view.state.generation, request: crypto.randomUUID(), ...details }),
  { changed: [runKey(session.project, run), keys.paired(session.project, 'builds')] })
}
export type RunStep = ReturnType<typeof useRunStep>

/** Text typed as "Request changes" waits here, in memory, until the Plan page shows it. */
export const planChangesDraft = (plan: string) => `plan-changes/${plan}`
