/** Laboratory records belong to this machine, not to one project. */
export const labKey = (...rest: readonly string[]) => ['lab', ...rest] as const
/** One result of one compared experiment, as it is written in the address. */
export const itemKey = (column: number, ref: string) => `${column}.${ref}`
