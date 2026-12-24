import { useMemo, useState } from 'react'
import { Link } from 'react-router'
import { getDependencies, getNeighbourhood, getNode, getPath, type NodeDetail } from '../../api/architecture'
import { Button, MarginRow, SelectField, StatusWord, Tabs, TextField, TierMark, type Tab } from '../../ui'
import { Disclosure } from '../evidence/Codes'
import { measured, plural, sentence, words } from '../evidence/format'
import { HistoricalNotice, ReadView } from '../evidence/ReadView'
import { useAddress } from '../evidence/useExhibit'
import { useLink } from '../evidence/useLink'
import { visible } from '../evidence/visible'
import { ClassSetField } from './ClassSetField'
import { EdgeRow, NodeButton, SearchGaps } from './EdgeRows'
import { layered } from './layout'
import { useArch, useClassSet, useSelection } from './useScope'
import { useItems } from './useItems'
import { classSetText, classWord, COVERAGE, edgeItem, findingItem, kindWord, label, METRICS, shortLabel } from './words'

type Props = { node: string; revision: string }

export function NodeView({ node, revision }: Props) {
  const link = useLink()
  const detail = useArch(revision, ['node', node], (project, snapshot, signal) => getNode(project, snapshot, node, signal))
  return <ReadView query={detail} loading="Loading this part…" errorTitle="This part could not be read.">{value => {
    const item = value.node
    const reach = ['module', 'container', 'workspace'].includes(item.kind)
    const tabs: Tab[] = [
      { id: 'uses', label: 'Uses and used by', content: () => <Direct detail={value} revision={revision} /> },
      ...(reach ? [{ id: 'reach', label: 'Reach', content: () => <Reach node={node} revision={revision} isModule={item.kind === 'module'} /> }] : []),
      ...(item.kind === 'module' ? [{ id: 'map', label: 'Map', content: () => <Map node={node} revision={revision} /> }] : []),
      { id: 'record', label: 'Record', content: () => <Record detail={value} /> },
    ]
    return <>
      <div className="subject">
        {value.chain.length ? <p className="row">{[...value.chain].reverse().map(parent => <NodeButton key={parent.key} id={parent.key}>{shortLabel(parent.key)}</NodeButton>)}</p> : null}
        <h2>{item.key === 'workspace:.' ? label(item.key) : visible(item.name)}</h2>
        <p className="facts-line"><span>{sentence(kindWord(item))}</span>{item.language ? <span>{item.language}</span> : null}
          {Object.entries(item.metrics).map(([key, count]) => <span key={key}>{METRICS[key] ?? sentence(key)} {measured(count)}</span>)}</p>
        {item.catalog_entity_key ? <p><Link to={link('explore', { entity: item.catalog_entity_key })}>Open in Entities</Link></p> : null}
      </div>
      <HistoricalNotice reasons={value.freshness_reasons} />
      {COVERAGE[item.coverage_state] ? <aside className="gap-note" aria-label="Limits of this part"><p>{COVERAGE[item.coverage_state].text}</p></aside> : null}
      <Tabs label="Selected part" tabs={tabs} />
    </>
  }}</ReadView>
}

function Direct({ detail, revision }: { detail: NodeDetail; revision: string }) {
  const { cite, exhibit } = useItems([...detail.outgoing.map(edgeItem), ...detail.incoming.map(edgeItem), ...detail.diagnostics.map(findingItem)], revision, detail.freshness_reasons)
  const incomplete = COVERAGE[detail.node.coverage_state]
  return <div className="stack">
    <section className="stack-tight"><h3>Uses {detail.outgoing_total.toLocaleString()}</h3>
      {detail.outgoing.length ? <ol className="statements">{detail.outgoing.map(edge => <EdgeRow key={edge.key} edge={edge} cite={cite} side="out" />)}</ol> : <p className="muted">{incomplete ? 'Not known, because the file was not fully read.' : 'Nothing recorded.'}</p>}
      {detail.outgoing_total > detail.outgoing.length ? <p className="muted">The first {detail.outgoing.length} are listed.</p> : null}</section>
    <section className="stack-tight"><h3>Used by {detail.incoming_total.toLocaleString()}</h3>
      {detail.incoming.length ? <ol className="statements" start={detail.outgoing.length + 1}>{detail.incoming.map(edge => <EdgeRow key={edge.key} edge={edge} cite={cite} side="in" />)}</ol> : <p className="muted">Nothing recorded. An unresolved import elsewhere could still lead here.</p>}
      {detail.incoming_total > detail.incoming.length ? <p className="muted">The first {detail.incoming.length} are listed.</p> : null}</section>
    {detail.diagnostics.length ? <section className="stack-tight"><h3>Findings</h3><ul className="statements">{detail.diagnostics.map(findingItem).map(item => <MarginRow as="li" key={item.id} margin={<TierMark tier={item.tier} />}><div className="statement-line"><p>{item.statement}</p>{cite(item)}</div></MarginRow>)}</ul></section> : null}
    {detail.components.length ? <section className="stack-tight"><h3>In a circle</h3><ul>{detail.components.map(item => <li key={item.key}>{plural(item.members.length, item.level === 'module' ? 'file' : 'folder')} depend on each other, {classSetText(item.class_set)}.</li>)}</ul></section> : null}
    {exhibit}
  </div>
}

const PATH: Record<string, string> = {
  found: 'A chain of imports exists.', not_found: 'No chain exists. Every import on the way was resolved.', not_found_in_observed_graph: 'No chain was found, but some imports are unknown.', not_found_within_bounds: 'No chain was found before the search reached its limit.',
}

function Reach({ node, revision, isModule }: Props & { isModule: boolean }) {
  const [params, change] = useAddress()
  const [classSet] = useClassSet()
  const direction = params.get('reach') === 'in' ? 'in' : 'out'
  const goal = params.get('to') ?? ''
  const [target, setTarget] = useState(goal.replace(/^module:/, ''))
  const found = useArch(revision, ['dependencies', node, direction, classSet], (project, snapshot, signal) => getDependencies(project, snapshot, node, direction, classSet, signal))
  const path = useArch(revision, ['path', node, goal, classSet], (project, snapshot, signal) => getPath(project, snapshot, node, goal, classSet, signal), isModule && goal !== '')
  return <div className="stack">
    <div className="controls"><SelectField label="Direction" value={direction} onChange={event => change({ reach: event.target.value === 'in' ? 'in' : null }, { replace: true })}><option value="out">What it uses</option><option value="in">What uses it</option></SelectField><ClassSetField /></div>
    <ReadView query={found} loading="Following the imports…" errorTitle="The search could not be completed.">{value => <>
      <p>{plural(value.reached.length, 'file')}, directly or through others{value.search === 'complete' ? '' : `. The search stopped early (${words(value.search)})`}.</p>
      {value.reached.length ? <ul className="reach-list">{value.reached.slice(0, 200).map(item => <li key={item.node}><NodeButton id={item.node} /> <span className="muted">{plural(item.depth, 'step')} away</span>
        {item.path.length > 1 ? <Disclosure label="How"><ol>{item.path.map(key => { const edge = value.edges[key]; return <li key={key}>{edge ? <>{label(edge.source_key)} imports {label(edge.target_key ?? '')} <span className="muted">{classWord(edge.import_class)}</span></> : 'Not recorded'}</li> })}</ol></Disclosure> : null}</li>)}</ul> : null}
      {value.reached.length > 200 ? <p className="muted">The first 200 are listed.</p> : null}
      <SearchGaps gaps={value.gaps} />
    </>}</ReadView>
    {isModule ? <section className="stack-tight"><h3>Find a chain to another file</h3>
      <form className="search-line" onSubmit={event => { event.preventDefault(); const text = target.trim(); change({ to: text ? text.startsWith('module:') ? text : `module:${text}` : null }) }}>
        <TextField label="File path" evidence value={target} onChange={event => setTarget(event.target.value)} /><Button type="submit" disabled={!target.trim()}>Find</Button></form>
      {goal ? <ReadView query={path} loading="Searching…" errorTitle="The search could not be completed.">{value => <>
        <p><StatusWord tone={value.status === 'found' || value.status === 'not_found' ? 'ok' : 'warn'}>{PATH[value.status] ?? sentence(value.status)}</StatusWord></p>
        {value.path.length ? <ol className="statements">{value.path.map(edge => <MarginRow as="li" key={edge.key} margin={<TierMark tier={edge.tier} />}><p>{label(edge.source_key)} imports <NodeButton id={edge.target_key ?? ''} /> <span className="muted">{classWord(edge.import_class)}</span></p></MarginRow>)}</ol> : <SearchGaps gaps={value.gaps} />}</>}</ReadView> : null}
    </section> : null}
  </div>
}

function Map({ node, revision }: Props) {
  const { select } = useSelection()
  const [classSet] = useClassSet()
  const near = useArch(revision, ['neighbourhood', node, classSet], (project, snapshot, signal) => getNeighbourhood(project, snapshot, node, classSet, 1, signal))
  const layout = useMemo(() => near.data ? layered(near.data.nodes.map(item => item.key), near.data.edges.map(edge => ({ source: edge.source_key, target: edge.target_key ?? '' }))) : null, [near.data])
  const at = new globalThis.Map(layout?.nodes.map(item => [item.key, item]))
  return <div className="stack"><div className="controls"><ClassSetField /></div>
    <ReadView query={near} loading="Drawing the map…" errorTitle="The map could not be drawn.">{value => <>
      <p className="muted">Files that import it and files it imports. An arrow points to the imported file.{value.truncated ? ` ${value.nodes.length} of ${value.total_nodes} files are shown.` : ''}</p>
      {layout ? <div className="diagram" tabIndex={0} role="region" aria-label="Map"><svg role="img" aria-label={`Files next to ${shortLabel(node)}. The same files are listed below.`} width={layout.width} height={layout.height}>
        <defs><marker id="arch-arrow" viewBox="0 0 10 10" refX="10" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M 0 0 L 10 5 L 0 10 z" className="map-arrow" /></marker></defs>
        {value.edges.map(edge => { const [a, b] = [at.get(edge.source_key), at.get(edge.target_key ?? '')]; return a && b ? <line key={edge.key} className={`map-edge tier-line-${edge.tier}`} x1={a.x + 180} y1={a.y + 14} x2={b.x} y2={b.y + 14} markerEnd="url(#arch-arrow)" /> : null })}
        {layout.nodes.map(item => <g key={item.key} transform={`translate(${item.x},${item.y})`} className={`map-node${item.key === node ? ' is-origin' : ''}`} onClick={() => select(item.key)}><rect width="180" height="28" /><text x="8" y="18">{shortLabel(item.key).slice(0, 25)}</text><title>{label(item.key)}</title></g>)}
      </svg></div> : null}
      <ul className="reach-list" aria-label="Files on the map">{value.nodes.filter(item => item.key !== node).map(item => {
        const [uses, used] = [value.edges.some(edge => edge.source_key === node && edge.target_key === item.key), value.edges.some(edge => edge.target_key === node && edge.source_key === item.key)]
        return <li key={item.key}><NodeButton id={item.key} /> <span className="muted">{uses && used ? 'imported by it, and imports it' : uses ? 'imported by it' : used ? 'imports it' : 'connected through another file'}</span></li>
      })}</ul>
    </>}</ReadView></div>
}

function Record({ detail }: { detail: NodeDetail }) {
  const { node } = detail
  const plain = Object.entries(node.attributes).filter(([, value]) => ['string', 'number', 'boolean'].includes(typeof value))
  const rest = Object.fromEntries(Object.entries(node.attributes).filter(([, value]) => typeof value === 'object' && value !== null))
  return <div className="stack"><dl className="record">
    <dt>Key</dt><dd><code>{visible(node.key)}</code></dd>
    {node.locator ? <><dt>File</dt><dd><code>{visible(node.locator)}</code></dd></> : null}
    <dt>Read</dt><dd>{sentence(node.coverage_state)}</dd>
    {plain.map(([key, value]) => <div key={key} style={{ display: 'contents' }}><dt>{sentence(key)}</dt><dd>{visible(value === true ? 'yes' : value === false ? 'no' : words(String(value)))}</dd></div>)}
    <dt>Evidence</dt><dd>{plural(node.evidence.length, 'record')}</dd></dl>
    {Object.keys(rest).length ? <Disclosure label="All recorded values"><pre tabIndex={0} role="region" aria-label="Recorded values">{visible(JSON.stringify(rest, null, 2))}</pre></Disclosure> : null}
  </div>
}
