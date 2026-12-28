import type { SnapshotSummary } from '../api/jobs'
import type { Snapshot } from '../api/snapshots'

export function snapshotSummary(snapshot: Snapshot): SnapshotSummary {
  const git = snapshot.git_metadata
  return { id: snapshot.id, sequence: snapshot.sequence, scan_completed_at: snapshot.scan_completed_at,
    scan_status: snapshot.scan_status, branch: git.branch ?? null, head_commit: git.head_commit ?? null, dirty: git.dirty ?? null }
}

export function snapshotRevision(snapshot: SnapshotSummary): string {
  if (!snapshot.branch && !snapshot.head_commit) return 'no Git commit recorded'
  return `${snapshot.branch ?? 'detached'} at ${snapshot.head_commit?.slice(0, 7) ?? 'no commit'}${snapshot.dirty ? ', uncommitted changes' : ''}`
}
