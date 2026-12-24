import { keys } from '../../api/keys'

/** Everything about one plan sits below its key, so one step refreshes the draft and its revisions. */
export const planKey = (project: string, plan: string, ...rest: string[]) => [...keys.plans(project), plan, ...rest] as const
