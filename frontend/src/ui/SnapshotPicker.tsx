import type { SnapshotSummary } from '../api/jobs'
import { Button } from './Button'
import { snapshotRevision } from './snapshotText'

const time = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' })

/** Snapshots by sequence, time and commit. "Latest" is its own choice, so nobody types an ID. */
export function SnapshotPicker({ snapshots, latest, selected, onChoose, more }: {
  snapshots: SnapshotSummary[]; latest: SnapshotSummary | null
  /** The pinned snapshot ID, or null while following the latest. */
  selected: string | null
  onChoose: (snapshot: string | null) => void
  more?: { busy: boolean; load: () => void } | null
}) {
  return <div className="stack">
    <ul className="choice-list" aria-label="Snapshots">
      <li><button type="button" className="choice" aria-current={selected === null} onClick={() => onChoose(null)}>
        <strong>Latest</strong><span className="muted">{latest ? `now #${latest.sequence}` : 'none yet'}</span></button></li>
      {snapshots.map(item => <li key={item.id}><button type="button" className="choice" aria-current={selected === item.id} onClick={() => onChoose(item.id)}>
        <strong>#{item.sequence}</strong><span>{time.format(new Date(item.scan_completed_at))}</span>
        <span className="muted">{snapshotRevision(item)}{item.scan_status === 'partial' ? ' · partial' : ''}</span>
      </button></li>)}
    </ul>
    {more ? <Button variant="quiet" busy={more.busy} onClick={more.load}>Show earlier snapshots</Button> : null}
  </div>
}
