/**
 * Every query and mutation key. Prefixes matter: invalidating `readiness(p, s)` refreshes every
 * stage of one snapshot, and `paired` holds everything that must vanish with the operator session.
 */
type Id = string

export const keys = {
  session: ['session'] as const,
  projects: ['projects'] as const,
  project: (project: Id) => ['project', project] as const,
  latestSnapshot: (project: Id) => ['project', project, 'snapshots', 'latest'] as const,
  snapshot: (project: Id, snapshot: Id) => ['project', project, 'snapshots', snapshot] as const,
  snapshotList: (project: Id) => ['project', project, 'snapshots', 'list'] as const,
  readiness: (project: Id, snapshot: Id) => ['project', project, 'readiness', snapshot] as const,
  stage: (project: Id, snapshot: Id, stage: string) => ['project', project, 'readiness', snapshot, stage] as const,
  /** The server's own ledger for the latest snapshot, including unfinished jobs. */
  ledger: (project: Id) => ['project', project, 'readiness', 'ledger'] as const,
  inventory: (project: Id, snapshot: Id, kind: 'artifacts' | 'changes', offset: number) =>
    ['project', project, 'inventory', snapshot, kind, offset] as const,
  chats: (project: Id) => ['project', project, 'chats'] as const,
  chat: (project: Id, chat: Id) => ['project', project, 'chats', chat] as const,
  plans: (project: Id) => ['project', project, 'plans'] as const,
  entities: (project: Id, snapshot: Id, filters: Record<string, string | undefined>) =>
    ['project', project, 'entities', snapshot, filters] as const,
  /** Results read from analysis runs. Below `entities`, so every finished stage refreshes them. */
  analysis: (project: Id, snapshot: Id, ...rest: readonly unknown[]) =>
    ['project', project, 'entities', snapshot, 'analysis', ...rest] as const,
  jobs: (project: Id) => ['project', project, 'jobs'] as const,
  workers: ['workers'] as const,
  /** Mutations: `useMutationState` finds a running stage after navigation. */
  runStage: (project: Id, stage?: string) => (stage ? ['run-stage', project, stage] : ['run-stage', project]) as readonly string[],
  /** Everything read under the operator session. */
  paired: (project: Id, ...rest: readonly unknown[]) => ['paired', project, ...rest] as const,
  allPaired: ['paired'] as const,
}
