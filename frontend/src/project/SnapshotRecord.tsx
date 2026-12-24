import { useQuery } from '@tanstack/react-query'
import { keys } from '../api/keys'
import { getSnapshot, type Artifact, type ArtifactChange, type Snapshot } from '../api/snapshots'
import { pinned } from '../api/query'
import { Page } from '../shell/Page'
import { AsyncView, DataTable, Digest, Panel, Tabs, Verdict } from '../ui'
import { ContentRecord } from './ContentRecord'
import { useProject } from './context'
import { countList, shownPath, words } from './display'
import { PagedTable } from './PagedTable'
import { StructureRecord } from './StructureRecord'
import './project.css'

const time = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'medium' })

/** Everything recorded about one snapshot: what was seen, what was left out, and what was read from it. */
export default function SnapshotRecord() {
  const { projectId, snapshotId } = useProject()
  const query = useQuery({ queryKey: keys.snapshot(projectId, snapshotId), queryFn: ({ signal }) => getSnapshot(projectId, snapshotId, signal), ...pinned })
  const scope = { projectId, snapshotId }
  return <Page title="Snapshot record" description="What was read from the repository, and what was left out.">
    <AsyncView query={query} loading="Loading the snapshot…">{snapshot =>
      <Tabs label="Snapshot record" tabs={[
        { id: 'observation', label: 'Observation', content: () => <Observation snapshot={snapshot} /> },
        { id: 'changes', label: 'Changes', content: () => <Changes key={snapshotId} {...scope} /> },
        { id: 'inventory', label: 'Inventory', content: () => <Inventory key={snapshotId} {...scope} /> },
        { id: 'structure', label: 'Structure', content: () => <StructureRecord key={snapshotId} {...scope} /> },
        { id: 'content', label: 'Content', content: () => <ContentRecord key={snapshotId} {...scope} /> },
      ]} />}
    </AsyncView>
  </Page>
}

function Observation({ snapshot }: { snapshot: Snapshot }) {
  const git = snapshot.git_metadata
  const coverage = snapshot.fingerprint_coverage
  const complete = snapshot.scan_status === 'complete'
  return <div className="record-section">
    <Verdict tone={complete ? 'ok' : 'warn'} status={complete ? 'Complete observation' : 'Partial observation'} gaps={snapshot.warnings.length}
      reason={complete ? 'Every entry covered by the inventory rules was read.' : 'Some entries could not be read, so later results may miss them.'} />
    <dl className="record">
      <dt>Snapshot</dt><dd>#{snapshot.sequence} <Digest value={snapshot.id} label="snapshot ID" /></dd>
      <dt>Folder</dt><dd><code>{shownPath(snapshot.canonical_root)}</code></dd>
      <dt>Read</dt><dd>{time.format(new Date(snapshot.scan_started_at))} to {time.format(new Date(snapshot.scan_completed_at))}</dd>
      <dt>Git</dt><dd>{git.state === 'available'
        ? <>{git.branch ?? 'detached'} · <code>{git.head_commit?.slice(0, 12) ?? 'no commit'}</code> · {git.dirty === null ? 'uncommitted changes not known' : git.dirty ? 'uncommitted changes' : 'no uncommitted changes'}</>
        : git.state === 'not_repository' ? 'Not a Git repository' : 'Git data could not be read'}</dd>
      <dt>Files</dt><dd>{snapshot.summary.included_regular_files.toLocaleString()} included, {snapshot.summary.excluded_regular_files.toLocaleString()} excluded, {snapshot.summary.included_bytes.toLocaleString()} bytes</dd>
      <dt>Languages</dt><dd>{countList(snapshot.summary.language_counts)}</dd>
      <dt>Categories</dt><dd>{countList(snapshot.summary.tag_counts)}</dd>
      <dt>Exclusions</dt><dd>{countList(snapshot.summary.exclusion_reason_counts)}</dd>
      <dt>Fingerprints</dt><dd>{coverage ? `${coverage.fingerprinted_files.toLocaleString()} of ${coverage.eligible_files.toLocaleString()} eligible files` : 'Not recorded for this snapshot'}</dd>
      <dt>Manifest</dt><dd>{snapshot.content_manifest ? <Digest value={snapshot.content_manifest} label="content manifest" /> : 'None, because fingerprint coverage is incomplete'}</dd>
    </dl>
    <p className="muted">An excluded folder counts as one entry; the files in it were not counted. Global Git ignore settings are not used.</p>
    {snapshot.warnings.length ? <Panel title="Warnings"><DataTable caption="Entries that limit this observation" rows={snapshot.warnings} empty="No warnings."
      rowKey={warning => `${warning.code}/${warning.locator}`} columns={[
        { id: 'message', header: 'Warning', cell: warning => warning.message },
        { id: 'path', header: 'Path', cell: warning => warning.locator ? <code>{shownPath(warning.locator)}</code> : 'Whole repository' },
        { id: 'code', header: 'Code', cell: warning => <code>{warning.code}</code> },
      ]} /></Panel> : null}
  </div>
}

type Scope = { projectId: string; snapshotId: string }

function Changes({ projectId, snapshotId }: Scope) {
  return <PagedTable<ArtifactChange> queryKey={['project', projectId, 'inventory', snapshotId, 'changes']} path={`/projects/${projectId}/snapshots/${snapshotId}/changes`}
    caption="Compared with the snapshot before it" noun="entries" empty="Nothing to compare." limit={100}
    rowKey={change => `${change.state}/${change.locator}`} columns={[
      { id: 'state', header: 'Change', cell: change => words(change.state.toLowerCase()) },
      { id: 'path', header: 'Path', cell: change => <code>{shownPath(change.locator)}</code> },
      { id: 'reason', header: 'Basis', cell: change => words(change.reason) },
    ]} />
}

function Inventory({ projectId, snapshotId }: Scope) {
  return <PagedTable<Artifact> queryKey={['project', projectId, 'inventory', snapshotId, 'artifacts']} path={`/projects/${projectId}/snapshots/${snapshotId}/artifacts`}
    caption="Entries observed in the repository" noun="entries" empty="No entries." limit={100} rowKey={artifact => artifact.id} columns={[
      { id: 'path', header: 'Path', cell: artifact => <code>{shownPath(artifact.locator)}</code> },
      { id: 'kind', header: 'Kind', cell: artifact => words(artifact.kind) },
      { id: 'language', header: 'Language', cell: artifact => artifact.language ?? '' },
      { id: 'size', header: 'Bytes', numeric: true, cell: artifact => artifact.size_bytes?.toLocaleString() ?? 'not read' },
      { id: 'excluded', header: 'Excluded because', cell: artifact => artifact.exclusion_reasons.map(words).join(', ') },
    ]} />
}
