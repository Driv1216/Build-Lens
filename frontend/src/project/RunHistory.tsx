import { StatusWord } from '../ui'
import { PagedTable } from './PagedTable'

type Run = { revision: number; outcome: string; quarantined: boolean; superseded: boolean; completed_at?: string }
const time = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' })

/** Every retained run of one stage. Opening an old one never makes it current. */
export function RunHistory<T extends Run>({ scope, path, idOf, current, onOpen }: {
  scope: readonly unknown[]; path: string; idOf: (run: T) => string; current?: string; onOpen: (run: T) => void
}) {
  return <details><summary>All runs</summary>
    <PagedTable<T> queryKey={scope} path={path} caption="Retained runs, newest first" noun="runs" empty="No runs." rowKey={idOf} columns={[
      { id: 'run', header: 'Run', cell: run => <button type="button" className="sort" aria-label={`Open run ${run.revision}`} onClick={() => onOpen(run)}>#{run.revision}{idOf(run) === current ? ' (shown)' : ''}</button> },
      { id: 'outcome', header: 'Outcome', cell: run => <StatusWord tone={run.outcome === 'failed' ? 'fail' : run.outcome === 'partial' ? 'warn' : 'none'}>{run.outcome}</StatusWord> },
      { id: 'time', header: 'Finished', cell: run => run.completed_at ? time.format(new Date(run.completed_at)) : '' },
      { id: 'standing', header: 'Standing', cell: run => [run.quarantined && 'quarantined', run.superseded && 'superseded'].filter(Boolean).join(', ') },
    ]} />
  </details>
}
