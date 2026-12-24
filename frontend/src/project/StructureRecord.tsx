import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { http } from '../api/http'
import { keys } from '../api/keys'
import { pinned } from '../api/query'
import type { ArtifactAnalysis, Extraction, ImportReference, Structure, Symbol, SymbolDetail } from '../api/structure'
import { AsyncView, Button, Digest, EmptyState, Panel } from '../ui'
import { importText, shownPath, words } from './display'
import { PagedTable } from './PagedTable'
import type { StructureStatus } from './readiness'
import { RunHistory } from './RunHistory'

/** Each extractor carries its own contract. A changed contract is never shown as current. */
function extractionText(item: Extraction): string {
  return `${item.extractor} (${item.outcome}, ${item.execution_mode}${item.contract_current ? '' : ', contract changed, not current'})`
}

/** Declarations and imports parsed from the files. Nothing was executed or resolved. */
export function StructureRecord({ projectId, snapshotId }: { projectId: string; snapshotId: string }) {
  const base = `/projects/${projectId}/snapshots/${snapshotId}/structure`
  const status = useQuery({ queryKey: keys.stage(projectId, snapshotId, 'structure'), queryFn: ({ signal }) => http.get<StructureStatus>(`${base}/status`, { signal }) })
  const [history, setHistory] = useState<Structure | null>(null)
  return <AsyncView query={status} loading="Loading structure…" empty={{ when: value => !value.active_run && !value.latest_attempt,
    view: <EmptyState title="Structure has not been analysed for this snapshot."><p>Start it from Readiness.</p></EmptyState> }}>{value => {
    const run = history ?? value.active_run
    return <div className="record-section">
      {history ? <div className="notice notice-warn"><p>Showing historical run #{history.revision}, not the current structure.</p><Button onClick={() => setHistory(null)}>Show the current run</Button></div> : null}
      {run ? <Summary run={run} /> : <p>No run has been published. The latest attempt, #{value.latest_attempt?.revision}, {value.latest_attempt?.outcome === 'failed' ? 'failed' : 'was not published'}.</p>}
      {run?.quarantined ? <p role="alert">This run is quarantined, so its evidence is unavailable. Analyse structure again to replace it.</p> : null}
      {run && !run.quarantined ? <RunDetail key={run.analysis_id} base={base} scope={['project', projectId, 'record', snapshotId, 'structure', run.analysis_id]} run={run.analysis_id} /> : null}
      <RunHistory<Structure> scope={['project', projectId, 'record', snapshotId, 'structure-runs', value.latest_attempt?.revision ?? 0]} path={`${base}/runs`} idOf={item => item.analysis_id} current={run?.analysis_id} onOpen={setHistory} />
    </div>
  }}</AsyncView>
}

function Summary({ run }: { run: Structure }) {
  return <div className="stack"><p>{run.summary.symbols.toLocaleString()} declarations and {run.summary.imports.toLocaleString()} imports in {run.summary.modules.toLocaleString()} modules. {run.summary.failed.toLocaleString()} files failed to parse and {run.summary.skipped.toLocaleString()} were skipped.</p>
    <p className="muted">{run.observation_note}</p></div>
}

function RunDetail({ base, scope, run }: { base: string; scope: readonly unknown[]; run: string }) {
  const [selected, setSelected] = useState<Symbol | null>(null)
  const query = `run_id=${encodeURIComponent(run)}`
  return <>
    <Panel title="Declarations" level={3}>
      <PagedTable<Symbol> queryKey={[...scope, 'symbols']} path={`${base}/symbols?${query}`} caption="Parsed declarations" noun="declarations" empty="No declarations were found."
        rowKey={item => item.id} columns={[
          { id: 'name', header: 'Name', cell: item => <button type="button" className="sort" onClick={() => setSelected(item)}><code>{shownPath(item.qualified_name)}</code></button> },
          { id: 'kind', header: 'Kind', cell: item => `${words(item.kind)}${item.declaration_form && item.declaration_form !== 'def' ? `, ${words(item.declaration_form)}` : ''}` },
          { id: 'export', header: 'Exported', cell: item => item.exported ? words(item.exported) : '' },
          { id: 'where', header: 'Where', cell: item => <code>{shownPath(item.locator)}:{item.declaration_span.start_line}</code> },
        ]} />
      {selected ? <SymbolPanel key={selected.id} path={`${base}/symbols/${selected.id}?${query}`} scope={[...scope, 'symbol', selected.id]} onClose={() => setSelected(null)} /> : null}
    </Panel>
    <Panel title="Imports" level={3}>
      <PagedTable<ImportReference> queryKey={[...scope, 'imports']} path={`${base}/imports?${query}`} caption="Imports as written, not resolved" noun="imports" empty="No imports were found."
        rowKey={item => item.id} columns={[
          { id: 'import', header: 'Import', cell: item => <code>{shownPath(importText(item))}</code> },
          { id: 'where', header: 'Where', cell: item => <code>{shownPath(item.locator)}{item.span?.start_line ? `:${item.span.start_line}` : ''}</code> },
        ]} />
    </Panel>
    <Panel title="Files" level={3}>
      <PagedTable<ArtifactAnalysis> queryKey={[...scope, 'artifacts']} path={`${base}/artifacts?${query}`} caption="Outcome for each source file" noun="files" empty="No files were analysed."
        rowKey={item => item.id} columns={[
          { id: 'path', header: 'Path', cell: item => <code>{shownPath(item.locator)}</code> },
          { id: 'outcome', header: 'Outcome', cell: item => `${item.outcome}${item.execution_mode === 'reused' ? ', reused' : ''}` },
          { id: 'symbols', header: 'Declarations', numeric: true, cell: item => item.symbol_count.toLocaleString() },
          { id: 'imports', header: 'Imports', numeric: true, cell: item => item.import_count.toLocaleString() },
          { id: 'notes', header: 'Notes', cell: item => [...item.diagnostics.map(diagnostic => diagnostic.message || diagnostic.code), ...(item.extractions ?? []).map(extractionText)].join('; ') },
        ]} />
    </Panel>
  </>
}

function SymbolPanel({ path, scope, onClose }: { path: string; scope: readonly unknown[]; onClose: () => void }) {
  const detail = useQuery({ queryKey: scope, queryFn: ({ signal }) => http.get<SymbolDetail>(path, { signal }), ...pinned })
  return <div className="notice"><AsyncView query={detail} loading="Loading the declaration…">{symbol => <>
    <p className="notice-title"><code>{symbol.qualified_name}</code></p>
    {symbol.stable_identity_id ? <p>Identity <Digest value={symbol.stable_identity_id} label="identity" /> {symbol.continuity_reason ? <span className="muted">{words(symbol.continuity_reason)}</span> : null}</p> : null}
    <ul>{symbol.parameters?.map(item => <li key={item.name}><code>{item.name}</code> {words(item.kind)}
      {item.annotation ? <>, <code>{item.annotation.text ?? 'annotation omitted'}</code></> : null}
      {item.has_default ? <>, default <code>{item.default?.omitted ? 'omitted' : item.default?.text ?? 'not recorded'}</code></> : null}</li>)}</ul>
    {symbol.return_annotation ? <p>Returns <code>{symbol.return_annotation.text}</code></p> : null}
    {symbol.decorators.map(item => <p key={item.ordinal}>Decorator <code>{item.expression.text}</code></p>)}
  </>}</AsyncView><Button onClick={onClose}>Close</Button></div>
}
