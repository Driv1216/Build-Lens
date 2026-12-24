import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { http } from '../api/http'
import { keys } from '../api/keys'
import type { ArtifactOutcome, Chunk, ProcessingRun, ProcessingStatus } from '../api/processing'
import { pinned } from '../api/query'
import { AsyncView, Button, Digest, EmptyState, Panel, SourceLines, StatusWord } from '../ui'
import { countList, shownPath, words } from './display'
import { PagedTable } from './PagedTable'
import { reasonText } from './readiness'
import { RunHistory } from './RunHistory'

/** The citable parts made from file content. Stale content is listed as history, never as current. */
export function ContentRecord({ projectId, snapshotId }: { projectId: string; snapshotId: string }) {
  const base = `/projects/${projectId}/snapshots/${snapshotId}/processing`
  const status = useQuery({ queryKey: keys.stage(projectId, snapshotId, 'processing'), queryFn: ({ signal }) => http.get<ProcessingStatus>(base, { signal }) })
  const [history, setHistory] = useState<ProcessingRun | null>(null)
  return <AsyncView query={status} loading="Loading content…" empty={{ when: value => !value.active_run && !value.latest_attempt,
    view: <EmptyState title="Content has not been processed for this snapshot."><p>Start it from Readiness.</p></EmptyState> }}>{value => {
    const run = history ?? value.active_run ?? value.latest_attempt!
    const current = !history && value.active_run !== null
    const readable = history ? !history.quarantined : value.active_freshness === 'fresh'
    return <div className="record-section">
      {history ? <div className="notice notice-warn"><p>Showing historical run #{history.revision}, not the current content.</p><Button onClick={() => setHistory(null)}>Show the current run</Button></div>
        : <p>{current ? <>Run #{run.revision} is <StatusWord tone={value.active_freshness === 'fresh' ? 'ok' : 'warn'}>{value.active_freshness}</StatusWord>.</> : `Nothing has been published. Run #${run.revision} ended as ${run.outcome}.`} <span className="muted">{countList(run.coverage ?? {})}</span></p>}
      {!history && value.freshness_reasons?.length ? <ul>{value.freshness_reasons.map(reason => <li key={reason}>{reasonText(reason)}</li>)}</ul> : null}
      {run.quarantined ? <p role="alert">This run is quarantined, so its content is unavailable. Process content again to replace it.</p> : null}
      <RunDetail key={run.run_id} base={base} scope={['project', projectId, 'record', snapshotId, 'content', run.run_id]} run={run.run_id} readable={readable} />
      <RunHistory<ProcessingRun> scope={['project', projectId, 'record', snapshotId, 'content-runs', value.latest_attempt?.revision ?? 0]} path={`${base}/runs`} idOf={item => item.run_id} current={run.run_id} onOpen={setHistory} />
    </div>
  }}</AsyncView>
}

function RunDetail({ base, scope, run, readable }: { base: string; scope: readonly unknown[]; run: string; readable: boolean }) {
  const [selected, setSelected] = useState<Chunk | null>(null)
  const query = `run_id=${encodeURIComponent(run)}`
  return <>
    {readable ? <Panel title="Parts" level={3}>
      <PagedTable<Chunk> queryKey={[...scope, 'chunks']} path={`${base}/chunks?${query}`} caption="Citable parts of the files" noun="parts" empty="No parts were made." rowKey={item => item.id} columns={[
        { id: 'where', header: 'Where', cell: item => <button type="button" className="sort" onClick={() => setSelected(item)}><code>{shownPath(item.locator)}</code></button> },
        { id: 'lines', header: 'Lines', numeric: true, cell: item => `${item.span.start_line}–${item.span.end_line}` },
        { id: 'kind', header: 'Kind', cell: item => words(item.kind) },
      ]} />
      {selected ? <ChunkPanel key={selected.id} path={`${base}/chunks/${selected.id}?${query}`} scope={[...scope, 'chunk', selected.id]} onClose={() => setSelected(null)} /> : null}
    </Panel> : null}
    <Panel title="Files" level={3}>
      <PagedTable<ArtifactOutcome> queryKey={[...scope, 'artifacts']} path={`${base}/artifacts?${query}`} caption="Outcome for each file" noun="files" empty="No files." rowKey={item => item.id} columns={[
        { id: 'path', header: 'Path', cell: item => <code>{shownPath(item.locator)}</code> },
        { id: 'outcome', header: 'Outcome', cell: item => `${words(item.outcome)}${item.execution_mode === 'reused' ? ', reused' : ''}` },
        { id: 'chunks', header: 'Parts', numeric: true, cell: item => item.chunk_count.toLocaleString() },
        { id: 'notes', header: 'Notes', cell: item => item.diagnostics.map(diagnostic => diagnostic.message || diagnostic.code).join('; ') },
      ]} />
    </Panel>
  </>
}

function ChunkPanel({ path, scope, onClose }: { path: string; scope: readonly unknown[]; onClose: () => void }) {
  const detail = useQuery({ queryKey: scope, queryFn: ({ signal }) => http.get<Chunk>(path, { signal }), ...pinned })
  return <div className="notice"><AsyncView query={detail} loading="Loading the source…">{chunk => <>
    <p className="notice-title"><code>{shownPath(chunk.locator)}</code> lines {chunk.span.start_line}–{chunk.span.end_line}</p>
    <SourceLines text={chunk.content ?? ''} start={chunk.span.start_line} label={`Source of ${shownPath(chunk.locator)}`} />
    <p>Part <Digest value={chunk.stable_key} label="part key" /></p>
  </>}</AsyncView><Button onClick={onClose}>Close</Button></div>
}
