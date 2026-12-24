import type { ReactNode } from 'react'
import { useInfiniteQuery } from '@tanstack/react-query'
import { getCycles, getDiagnostics, getOverview } from '../../api/architecture'
import { keys } from '../../api/keys'
import { useProject } from '../../project/context'
import { AsyncView, Button, MarginRow, SelectField, TierMark } from '../../ui'
import { codeSentence } from '../evidence/codeText'
import { Disclosure } from '../evidence/Codes'
import { plural, sentence } from '../evidence/format'
import { ReadView } from '../evidence/ReadView'
import { useAddress } from '../evidence/useExhibit'
import { visible } from '../evidence/visible'
import { EdgeRow, NodeButton } from './EdgeRows'
import { useItems } from './useItems'
import { useArch } from './useScope'
import { classSetText, classWord, edgeItem, findingItem, findingTitle, label, RESOLUTION, type Item } from './words'

type Props = { revision: string }
type Coverage = {
  alias?: { statements: number; prefixes: Record<string, number> }
  statements?: { by_resolution?: Record<string, number>; by_class?: Record<string, number>; unresolved_reasons?: Record<string, number> }
}
const PARTS: Record<string, string> = {
  module: 'Files', container: 'Folders', workspace: 'Workspaces', external_package: 'Packages', api_endpoint: 'Endpoints', client_call: 'Requests', external_destination: 'External hosts',
  db_table: 'Database tables', frontend_route: 'Browser routes', router: 'Routers', layer_candidate: 'Layer orders', functional_slice: 'Feature groups',
}

export function Counts({ values, name = sentence }: { values: Record<string, number>; name?: (key: string) => ReactNode }) {
  return <dl className="record">{Object.entries(values).sort((a, b) => b[1] - a[1]).map(([key, count]) => <div key={key} style={{ display: 'contents' }}><dt>{name(key)}</dt><dd className="numeric">{count.toLocaleString()}</dd></div>)}</dl>
}

export function OverviewView({ revision }: Props) {
  const [, change] = useAddress()
  const overview = useArch(revision, ['overview'], getOverview)
  return <ReadView query={overview} loading="Loading the overview…" errorTitle="The overview could not be read.">{value => {
    const coverage = value.coverage as Coverage
    const imports = coverage.statements
    const reasons = Object.entries(imports?.unresolved_reasons ?? {}).sort((a, b) => b[1] - a[1])
    const cycles = Object.values(value.component_counts).reduce((sum, count) => sum + count, 0)
    return <div className="stack">
      <div className="arch-columns">
        <section className="stack-tight"><h3>Parts</h3><Counts values={value.node_counts} name={key => PARTS[key] ?? sentence(key)} /></section>
        <section className="stack-tight"><h3>Import statements</h3>{imports?.by_resolution ? <Counts values={imports.by_resolution} name={key => RESOLUTION[key] ?? sentence(key)} /> : <p className="muted">Not measured.</p>}</section>
        <section className="stack-tight"><h3>When imports run</h3>{imports?.by_class ? <Counts values={imports.by_class} name={key => sentence(classWord(key)!)} /> : <p className="muted">Not measured.</p>}</section>
      </div>
      {reasons.length ? <section className="stack-tight" aria-label="Unresolved imports"><h3>Why imports are unresolved</h3>
        <ul>{reasons.map(([code, count]) => <li key={code}>{codeSentence(code)} <span className="muted">{plural(count, 'statement')}</span></li>)}</ul>
        {Object.keys(coverage.alias?.prefixes ?? {}).length ? <p className="muted">Aliases without a rule: {Object.entries(coverage.alias!.prefixes).map(([prefix, count]) => `${visible(prefix)} (${count})`).join(', ')}.</p> : null}</section> : null}
      <section className="stack-tight"><h3>Findings</h3>
        {Object.keys(value.diagnostic_counts).length ? <ul className="reach-list">{Object.entries(value.diagnostic_counts).sort((a, b) => b[1] - a[1]).map(([code, count]) => <li key={code}><button type="button" className="text-button" onClick={() => change({ view: 'diagnostics', code })}>{findingTitle(code)}</button> <span className="muted">{count.toLocaleString()}</span></li>)}</ul> : <p>None were recorded.</p>}
        <p>{cycles ? <button type="button" className="text-button" onClick={() => change({ view: 'cycles' })}>See the dependency circles</button> : 'No dependency circle was found.'}</p></section>
      <section className="stack-tight"><h3>Workspaces</h3><ul className="reach-list">{value.workspaces.map(item => <li key={item.key}><NodeButton id={item.key} /> <span className="muted">{(item.attributes.manifests as string[] | undefined)?.join(', ') || 'no manifest'}</span></li>)}</ul></section>
    </div>
  }}</ReadView>
}

export function CyclesView({ revision }: Props) {
  const cycles = useArch(revision, ['cycles'], getCycles)
  const edges = cycles.data?.items.flatMap(item => item.witness.flatMap(key => cycles.data.edges[key] ?? [])) ?? []
  const { cite, exhibit } = useItems(edges.map(edgeItem), revision, cycles.data?.freshness_reasons ?? [])
  return <ReadView query={cycles} loading="Loading the circles…" errorTitle="The circles could not be read." empty={{ when: value => !value.items.length, view: <p>No dependency circle was found in the resolved imports. An unresolved import could still close one.</p> }}>{value => <div className="stack">
    <p className="muted">A circle in the imports. It does not mean that loading the program fails.</p>
    {value.items.map(item => <section key={item.key} className="stack-tight arch-cycle"><h3>{plural(item.members.length, item.level === 'module' ? 'file' : 'folder')} depend on each other</h3>
      <p className="muted">Found {classSetText(item.class_set)}.{item.level === 'container' ? item.attributes.module_cycle_underlying ? ' The files inside also form a circle.' : ' The files inside do not form a circle.' : ''}</p>
      <ol className="statements">{item.witness.map(key => value.edges[key] ? <EdgeRow key={key} edge={value.edges[key]} cite={cite} side="both" /> : null)}</ol>
      {item.members.length > item.witness.length ? <Disclosure label="Every member"><ul>{item.members.map(key => <li key={key}><NodeButton id={key} /></li>)}</ul></Disclosure> : null}</section>)}
    {exhibit}</div>}</ReadView>
}

export function FindingRow({ item, subjects, detail, cite }: { item: Item; subjects: string[]; detail?: string; cite: (item: Item) => ReactNode }) {
  return <MarginRow as="li" margin={<TierMark tier={item.tier} />}>
    <div className="statement-line"><p>{item.statement}</p>{cite(item)}</div>
    <p className="row">{subjects.slice(0, 4).map(key => <NodeButton key={key} id={key} />)}{subjects.length > 4 ? <span className="muted">and {subjects.length - 4} more</span> : null}</p>
    <p className="statement-meta">{detail ? <span>{detail}</span> : null}{item.gaps[0] ? <span>{codeSentence(item.gaps[0])}</span> : null}</p>
  </MarginRow>
}

export function FindingsView({ revision }: Props) {
  const { projectId, snapshotId } = useProject()
  const [params, change] = useAddress()
  const code = params.get('code') ?? ''
  const overview = useArch(revision, ['overview'], getOverview)
  const findings = useInfiniteQuery({
    queryKey: keys.analysis(projectId, snapshotId, 'architecture', revision, 'diagnostics', code), initialPageParam: 0,
    queryFn: ({ pageParam, signal }) => getDiagnostics(projectId, snapshotId, code, pageParam, signal),
    getNextPageParam: page => page.items.length && page.offset + page.items.length < page.total ? page.offset + page.items.length : undefined,
  })
  const rows = findings.data?.pages.flatMap(page => page.items) ?? []
  const { cite, exhibit } = useItems(rows.map(findingItem), revision, findings.data?.pages[0]?.freshness_reasons ?? [])
  const total = findings.data?.pages[0]?.total ?? 0
  return <div className="stack">
    <div className="controls"><SelectField className="wide" label="Kind" value={code} onChange={event => change({ code: event.target.value || null, evidence: null }, { replace: true })}><option value="">All kinds</option>
      {[...new Set([...Object.keys(overview.data?.diagnostic_counts ?? {}), ...(code ? [code] : [])])].map(key => <option key={key} value={key}>{findingTitle(key)}{overview.data?.diagnostic_counts[key] ? ` (${overview.data.diagnostic_counts[key]})` : ''}</option>)}</SelectField></div>
    <AsyncView query={findings} loading="Loading the findings…" errorTitle="The findings could not be read.">{() => <>
      <p className="muted">{plural(total, 'finding')}. A finding describes the code. It is not a fault by itself.</p>
      {rows.length ? <ol className="statements">{rows.map(row => <FindingRow key={row.ordinal} item={findingItem(row)} subjects={row.subjects} cite={cite}
        detail={Array.isArray(row.attributes.targets) ? visible((row.attributes.targets as string[]).map(label).join(', ')) : undefined} />)}</ol> : null}
      {findings.hasNextPage ? <Button busy={findings.isFetchingNextPage} onClick={() => { void findings.fetchNextPage() }}>Show more</Button> : null}
      {exhibit}</>}</AsyncView>
  </div>
}
