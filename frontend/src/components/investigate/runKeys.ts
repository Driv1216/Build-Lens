export const runsKey = (project: string) => ['project', project, 'investigations'] as const
export const runKey = (project: string, id: string, ...rest: (string | number)[]) => [...runsKey(project), id, ...rest] as const
