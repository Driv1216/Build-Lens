import { useState, type FormEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { buildContext, getEmbeddingHistory, retrievalSearch, type RankingPolicy, type RetrievalHit, type RetrievalMode, type RetrievalResponse, type SemanticSearchFilters } from '../api/embeddings'
import { keys } from '../api/keys'
import { useProject } from '../project/context'
import { Page } from '../shell/Page'
import { AsyncView, Button, EmptyState, Panel, SelectField, SourceLines, TextField } from '../ui'
import { ContextPackage } from './ask/ContextPackage'
import { PartExhibit } from './ask/PartExhibit'
import { MODES, filtersOf, foundBy, needsEmbeddings, useRetrieval } from './ask/retrieval'
import { MissingEmbeddings, ModeField, NarrowFields, type Narrowing } from './ask/RetrievalFields'
import { Cite } from './evidence/Cite'
import { Disclosure } from './evidence/Codes'
import { lineRange, measured, plural, when, words } from './evidence/format'
import { ReadView } from './evidence/ReadView'
import { useAddress, useExhibit } from './evidence/useExhibit'
import { visible } from './evidence/visible'
import './evidence/evidence.css'
import './ask/ask.css'

type Submitted = { query: string; mode: RetrievalMode; top: number; filters: SemanticSearchFilters }

/** Search without a model writing anything. The address holds the search, so it can be shared. */
export default function SearchPage() {
  const { projectId, snapshotId } = useProject()
  const [params] = useAddress()
  const retrieval = useRetrieval()
  const mode = params.get('mode')
  const narrow: Narrowing = { path: params.get('path') ?? '', language: params.get('language') ?? '', kind: params.get('part') ?? '' }
  const submitted: Submitted = {
    query: params.get('q') ?? '', mode: mode && mode in MODES ? mode as RetrievalMode : 'lexical',
    top: Math.min(50, Math.max(1, Number(params.get('top')) || 10)), filters: filtersOf(narrow),
  }
  return <Page className="case" title="Search text" description="Find source in this snapshot. No model writes anything here.">
    <SearchForm key={params.toString().replace(/&?evidence=[^&]*/, '')} submitted={submitted} narrow={narrow} fresh={!mode} retrieval={retrieval} />
    <MissingEmbeddings retrieval={retrieval} />
    {submitted.query ? <><Results key={`${projectId}/${snapshotId}`} submitted={submitted} /><Context submitted={submitted} retrieval={retrieval} /></>
      : <EmptyState title="Nothing searched yet."><p>Try a function name, a file path or a few words from the code.</p></EmptyState>}
    <IndexRecord retrieval={retrieval} />
  </Page>
}

function SearchForm({ submitted, narrow: initial, fresh, retrieval }: { submitted: Submitted; narrow: Narrowing; fresh: boolean; retrieval: ReturnType<typeof useRetrieval> }) {
  const [, change] = useAddress()
  const [query, setQuery] = useState(submitted.query)
  const [mode, setMode] = useState<RetrievalMode | null>(fresh ? null : submitted.mode)
  const [narrow, setNarrow] = useState(initial)
  const [top, setTop] = useState(String(submitted.top))
  const chosen = mode ?? retrieval.defaultMode
  const possible = !needsEmbeddings(chosen) || retrieval.semantic
  function submit(event: FormEvent) {
    event.preventDefault()
    if (!query.trim() || !possible) return
    change({ q: query.trim(), mode: chosen, path: narrow.path, language: narrow.language, part: narrow.kind, top: top === '10' ? null : top, evidence: null })
  }
  const set = Object.values(initial).filter(Boolean).length
  return <form className="ask-form" role="search" onSubmit={submit}>
    <div className="search-line"><TextField label="Search for" value={query} maxLength={4096} onChange={event => setQuery(event.target.value)} />
      <Button type="submit" variant="primary" disabled={!query.trim() || !possible}>Search</Button></div>
    <div className="controls"><ModeField value={chosen} retrieval={retrieval} onChange={setMode} /></div>
    <Disclosure label={set ? `Narrow the search, ${set} set` : 'Narrow the search'} open={set > 0}>
      <div className="controls"><NarrowFields value={narrow} onChange={setNarrow} />
        <TextField label="Most results" type="number" min={1} max={50} value={top} onChange={event => setTop(event.target.value)} /></div>
    </Disclosure>
  </form>
}

function Results({ submitted }: { submitted: Submitted }) {
  const { projectId, snapshotId } = useProject()
  const { open, show, close } = useExhibit()
  const results = useQuery({
    queryKey: keys.analysis(projectId, snapshotId, 'search', submitted),
    queryFn: ({ signal }) => retrievalSearch(projectId, snapshotId, submitted.mode, submitted.query, submitted.top, submitted.filters, signal),
  })
  return <Panel title="Results">
    <ReadView query={results} loading="Searching…" errorTitle="The search did not finish."
      empty={{ when: value => !value.hits.length, view: <EmptyState title={submitted.mode === 'exact' ? 'No declared name or path matches exactly.' : 'No part of this snapshot matches.'}>
        <p>Only text that was stored for this snapshot is searched. Excluded and unprocessed files are not.</p></EmptyState> }}>
      {value => {
        const selected = value.hits.findIndex(hit => `hit:${hit.chunk_id}` === open)
        return <div className="stack">
          <p className="muted" role="status">{plural(value.returned_count, 'result')}{value.candidates_truncated ? `, chosen from the first ${value.candidate_depth.toLocaleString()} candidates` : ''}</p>
          <ol className="hits">{value.hits.map((hit, index) => <li key={hit.chunk_id}>
            <div className="statement-line"><p><code>{visible(hit.locator)}</code> <span className="muted">{lineRange(hit.span.start_line, hit.span.end_line)}</span></p>
              <Cite number={index + 1} target={{ locator: hit.locator, start: hit.span.start_line, end: hit.span.end_line }} open={index === selected} onOpen={() => show(`hit:${hit.chunk_id}`)} /></div>
            <p className="statement-meta"><span>{words(hit.kind)}</span>{foundBy(hit).map(text => <span key={text}>{text}</span>)}</p>
            <SourceLines text={visible(preview(hit.content))} start={hit.span.start_line} label={`Result ${index + 1}, ${hit.locator}`} />
          </li>)}</ol>
          {selected >= 0 ? <HitExhibit hit={value.hits[selected]} number={selected + 1} result={value} onClose={close} /> : null}
        </div>
      }}
    </ReadView>
  </Panel>
}

const preview = (content: string) => { const lines = content.split('\n'); return lines.length > 8 ? `${lines.slice(0, 8).join('\n')}\n…` : content.replace(/\n$/, '') }

function HitExhibit({ hit, number, result, onClose }: { hit: RetrievalHit; number: number; result: RetrievalResponse; onClose: () => void }) {
  return <PartExhibit id={`hit:${hit.chunk_id}`} number={number} part={hit} basis="Stored source that matches the search. A match does not mean it answers your question." onClose={onClose}>
    <Disclosure label="How it was ranked"><dl className="record">
      {hit.exact_matches.map(match => <div key={`${match.field}:${match.value}`} style={{ display: 'contents' }}><dt>Exact</dt><dd>{words(match.field)} <code>{visible(match.value)}</code></dd></div>)}
      <dt>Words</dt><dd>{hit.lexical ? `rank ${hit.lexical.rank}, score ${hit.lexical.score.toFixed(3)}${Object.keys(hit.lexical.field_scores).length ? ` (${Object.entries(hit.lexical.field_scores).map(([field, score]) => `${words(field)} ${score.toFixed(3)}`).join(', ')})` : ''}` : 'not found by words'}</dd>
      <dt>Meaning</dt><dd>{hit.semantic ? `rank ${hit.semantic.rank}, similarity ${hit.semantic.cosine_similarity.toFixed(3)}, ${VECTOR[hit.semantic.execution_mode]}` : result.components.semantic.state === 'completed' ? 'not among the nearest parts' : 'not searched'}</dd>
      {hit.hybrid ? <><dt>Joined</dt><dd>{measured(hit.hybrid.lexical_contribution, 4)} from words, {measured(hit.hybrid.semantic_contribution, 4)} from meaning</dd></> : null}
      <dt>Rules</dt><dd><code>{result.policy.version}</code></dd>
    </dl></Disclosure>
  </PartExhibit>
}

const VECTOR = { generated: 'vector made in this run', reused: 'vector kept from the previous run', cached: 'vector taken from the stored vectors' }

/** The exact evidence package Ask would send for the same words. Nothing is sent here. */
function Context({ submitted, retrieval }: { submitted: Submitted; retrieval: ReturnType<typeof useRetrieval> }) {
  const { projectId, snapshotId } = useProject()
  const [ranking, setRanking] = useState<RankingPolicy | null>(null)
  const [asked, setAsked] = useState(false)
  const chosen = ranking ?? retrieval.defaultRanking
  const context = useQuery({
    queryKey: keys.analysis(projectId, snapshotId, 'context', submitted, chosen), enabled: asked,
    queryFn: ({ signal }) => buildContext(projectId, snapshotId, submitted.mode, chosen, submitted.query, submitted.filters, signal),
  })
  return <Panel title="What Ask would send for these words">
    <div className="stack">
      <div className="controls"><SelectField label="Order by" value={chosen} onChange={event => setRanking(event.target.value as RankingPolicy)}>
        <option value="local_cross_encoder" disabled={!retrieval.reranker.data?.available}>Local ranking model{retrieval.reranker.data?.available ? '' : ' (not installed)'}</option>
        <option value="retrieval_order">Search order</option></SelectField>
        {asked ? null : <Button onClick={() => setAsked(true)}>Assemble the evidence</Button>}
        <p className="muted">Nothing is sent from this page.</p></div>
      {asked ? <ReadView query={context} loading="Assembling the evidence…" errorTitle="The evidence could not be assembled.">{value => <ContextPackage value={value} />}</ReadView> : null}
    </div>
  </Panel>
}

function IndexRecord({ retrieval }: { retrieval: ReturnType<typeof useRetrieval> }) {
  const { projectId, snapshotId } = useProject()
  const [open, setOpen] = useState(false)
  const history = useQuery({ queryKey: keys.stage(projectId, snapshotId, 'embedding-runs'), enabled: open, queryFn: ({ signal }) => getEmbeddingHistory(projectId, snapshotId, signal) })
  const status = retrieval.embeddings.data
  return <details className="disclosure" onToggle={event => setOpen(event.currentTarget.open)}><summary>About the search index</summary><div className="disclosure-body">
    {status ? <dl className="record">
      <dt>Embedding model</dt><dd><code>{status.contract.model_id}</code>, {status.model.available ? 'installed' : 'not installed'}</dd>
      <dt>Embedded parts</dt><dd>{status.active_run ? status.active_run.chunk_count.toLocaleString() : 'none'}</dd>
      <dt>Ranking model</dt><dd>{retrieval.reranker.data ? <><code>{retrieval.reranker.data.contract.model_id}</code>, {retrieval.reranker.data.available ? 'installed' : 'not installed'}</> : 'not known'}</dd>
    </dl> : null}
    {status && !status.model.available ? <p className="muted">To install the embedding model, run <code>buildlens embeddings download-model</code> in a terminal.</p> : null}
    {open ? <AsyncView query={history} loading="Loading earlier runs…" empty={{ when: value => !value.items.length, view: <p className="muted">No embedding run was recorded.</p> }}>{value =>
      <ul>{value.items.map(run => <li key={run.run_id}>Run #{run.revision}, {when(run.completed_at)}: {run.outcome}, {plural(run.chunk_count, 'part')} ({measured(run.coverage.generated_chunks ?? run.coverage.embedded_chunks)} generated, {measured(run.coverage.reused_chunks)} reused, {measured(run.coverage.cached_chunks)} from stored vectors){run.quarantined ? ', quarantined' : ''}</li>)}</ul>}</AsyncView> : null}
  </div></details>
}
