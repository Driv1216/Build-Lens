import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'
import { getFlow, listEntries, type EntryKind, type FlowEntry } from '../../api/flow'
import { keys } from '../../api/keys'
import { useProject } from '../../project/context'
import { Page } from '../../shell/Page'
import { AsyncView, Button, EmptyState, SelectField, TextField, TierMark } from '../../ui'
import { CodeList, Disclosure } from '../evidence/Codes'
import { plural } from '../evidence/format'
import { NeedsBuild, ReadView } from '../evidence/ReadView'
import { useAddress } from '../evidence/useExhibit'
import { useLink } from '../evidence/useLink'
import { visible } from '../evidence/visible'
import '../evidence/evidence.css'
import { ENTRY_KINDS } from './format'
import './flows.css'
import { TraceView } from './TraceView'

/** Bounded walks over the verified flow model. A step is structure in the code, never an execution. */
export function FlowsPage() {
  const { projectId, snapshotId } = useProject()
  const [params, change] = useAddress()
  const link = useLink()
  const entry = params.get('entry') ?? ''
  const status = useQuery({ queryKey: keys.stage(projectId, snapshotId, 'flow'), queryFn: ({ signal }) => getFlow(projectId, snapshotId, signal) })
  const select = (key: string | null) => change({ entry: key, evidence: null, step: null })

  return <Page className="case" title="Flows" description="Follow an entry point through the code. Each step says how it is known. Nothing here is a recorded run."
    actions={<>{entry ? <Link to={link('impact', { entity: entry })}>Analyse impact</Link> : null}<Link to={link('claims')}>Check a claim</Link></>}>
    <ReadView query={status} loading="Checking the flow model…" errorTitle="The flow model could not be read.">{value => {
      if (value.freshness !== 'fresh') {
        const stale = value.freshness === 'stale'
        return <NeedsBuild stale={stale} title={stale ? 'The flow model is out of date.' : 'No flow model exists for this snapshot.'}>
          {stale ? <CodeList codes={value.freshness_reasons} /> : <p>{value.inputs_ready ? 'Everything it needs is ready.' : 'The catalog, the architecture model and the flow evidence come first.'}</p>}
        </NeedsBuild>
      }
      const revision = value.active_run?.run_id ?? ''
      return <div className="split"><div className={`split-grid${entry ? ' split-open' : ''}`}>
        <Entries revision={revision} selected={entry} onSelect={select} />
        <section className="split-detail" aria-label="Trace">
          {entry ? <><Button className="split-back" variant="quiet" onClick={() => select(null)}>All entry points</Button>
            <TraceView key={entry} entry={entry} revision={revision} /></>
            : <EmptyState title="Choose an entry point."><p>You see the calls it can lead to, and where the trail ends.</p></EmptyState>}
        </section>
      </div></div>
    }}</ReadView>
  </Page>
}

function Entries({ revision, selected, onSelect }: { revision: string; selected: string; onSelect: (key: string) => void }) {
  const { projectId, snapshotId } = useProject()
  const [params, change] = useAddress()
  const q = params.get('q') ?? ''
  const mode = params.get('mode') === 'hybrid' ? 'hybrid' : 'lexical'
  const kind = (params.get('kind') ?? 'http_endpoint') as EntryKind
  const [text, setText] = useState(q)
  const [node, setNode] = useState('')
  const options = q ? { q, mode } : { kind }
  const entries = useQuery({
    queryKey: keys.analysis(projectId, snapshotId, 'flow-entries', revision, options),
    queryFn: ({ signal }) => listEntries(projectId, snapshotId, options, signal),
  })
  return <aside className="split-list" aria-label="Entry points">
    <form className="filters" onSubmit={event => { event.preventDefault(); change({ q: text.trim() || null, mode: mode === 'hybrid' && text.trim() ? mode : null }) }}>
      <div className="search-line"><TextField label="Describe a flow" value={text} maxLength={500} onChange={event => setText(event.target.value)} /><Button type="submit">Find</Button></div>
      {q ? <div className="controls"><SelectField label="Search by" value={mode} onChange={event => change({ mode: event.target.value === 'hybrid' ? 'hybrid' : null }, { replace: true })}>
        <option value="lexical">Words</option><option value="hybrid">Words and meaning</option></SelectField>
        <Button variant="quiet" onClick={() => { setText(''); change({ q: null, mode: null }) }}>Clear the search</Button></div>
        : <SelectField label="Kind" value={kind} onChange={event => change({ kind: event.target.value === 'http_endpoint' ? null : event.target.value }, { replace: true })}>
          {Object.entries(ENTRY_KINDS).map(([value, name]) => <option key={value} value={value}>{name}</option>)}</SelectField>}
    </form>
    <AsyncView query={entries} loading="Loading entry points…" errorTitle="The entry points could not be read.">{value => <>
      <p className="muted">{q ? `${plural(value.total, 'candidate')} for “${q}”.${value.mode && value.mode !== mode ? ' Only words were searched.' : ''}` : plural(value.total, 'entry point')}{value.items.length < value.total ? ` The first ${value.items.length} are listed.` : ''}</p>
      {value.items.length ? <ul className="pick-list split-scroll">{value.items.map(item => <li key={item.key}>
        <button type="button" className="pick" aria-current={item.key === selected ? 'true' : undefined} onClick={() => onSelect(item.key)}>
          <span>{visible(item.label)}</span><EntryNote item={item} searched={Boolean(q)} />
        </button></li>)}</ul>
        : <p>{q ? 'No entry point leads to a match. Try other words.' : 'None of this kind were found. Files that were not read for flow evidence may contain more.'}</p>}
    </>}</AsyncView>
    <Disclosure label="Trace from a node key"><form className="search-line" onSubmit={event => { event.preventDefault(); if (node.trim()) onSelect(node.trim()) }}>
      <TextField label="Node key" evidence value={node} onChange={event => setNode(event.target.value)} /><Button type="submit" disabled={!node.trim()}>Trace</Button></form></Disclosure>
  </aside>
}

function EntryNote({ item, searched }: { item: FlowEntry; searched: boolean }) {
  return <><span className="pick-kind">{item.locator ? visible(item.locator) : ENTRY_KINDS[item.kind] ?? item.kind}</span>
    {item.tier && item.tier !== 'observed' && item.tier !== 'derived' ? <TierMark tier={item.tier} /> : null}
    {searched && item.reason ? <span className="pick-kind">Match {item.reason.hit_rank}{item.reason.chunk_locator ? ` in ${visible(item.reason.chunk_locator)}` : ''}, {item.reason.distance === 0 ? 'at the entry itself' : `${plural(item.reason.distance, 'call')} away`}</span> : null}</>
}
