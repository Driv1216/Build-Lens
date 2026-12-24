import { getView, type ArchNode, type ViewName, type ViewResult } from '../../api/architecture'
import { DataTable, TierMark } from '../../ui'
import { CodeList, Disclosure } from '../evidence/Codes'
import { inWords } from '../evidence/codeText'
import { measured, plural } from '../evidence/format'
import { ReadView } from '../evidence/ReadView'
import { visible } from '../evidence/visible'
import { NodeButton } from './EdgeRows'
import { FindingRow } from './GraphViews'
import { useItems } from './useItems'
import { useArch } from './useScope'
import { findingItem, label, shortLabel } from './words'

type Props = { revision: string }
const useView = (revision: string, name: ViewName) => useArch(revision, ['view', name], (project, snapshot, signal) => getView(project, snapshot, name, signal))
const strings = (value: unknown): string[] => Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : []
const record = (value: unknown): Record<string, unknown> => typeof value === 'object' && value !== null ? value as Record<string, unknown> : {}

function Findings({ value, revision }: { value: ViewResult; revision: string }) {
  const { cite, exhibit } = useItems(value.diagnostics.map(findingItem), revision, value.freshness_reasons)
  if (!value.diagnostics.length) return null
  return <section className="stack-tight"><h3>Findings</h3><ol className="statements">{value.diagnostics.map(item => <FindingRow key={item.ordinal} item={findingItem(item)} subjects={item.subjects} cite={cite} detail={strings(item.attributes.names).map(visible).join(', ') || undefined} />)}</ol>{exhibit}</section>
}

/** A view stops at its limit. Say so instead of presenting the part as the whole. */
function Cut({ value }: { value: ViewResult }) {
  return value.nodes_total > value.nodes.length ? <p className="muted">The first {value.nodes.length} of {value.nodes_total.toLocaleString()} are listed.</p> : null
}

const ORIGINS: Record<string, string> = {
  declared: 'Declared and imported', declared_only: 'Declared, no import found', declared_not_matched: 'Declared, no import has this name', imported_not_declared: 'Imported, not declared',
  not_matched_to_declaration: 'Imported, name matches no declaration', workspace_package: 'Part of this repository', mixed: 'Differs between workspaces', stdlib: 'Standard library', builtin: 'Built into Node',
}

export function PackagesView({ revision }: Props) {
  const view = useView(revision, 'integrations')
  return <ReadView query={view} loading="Loading the packages…" errorTitle="The packages could not be read.">{value => {
    const packages = value.nodes.filter(item => item.kind === 'external_package')
    const hosts = value.nodes.filter(item => item.kind === 'external_destination')
    const origin = (item: ArchNode) => String(item.attributes.origin ?? 'unknown')
    return <div className="stack">
      <p className="muted">From manifests and imports. A Python import is matched to a package by name only, so some stay unmatched.</p>
      <DataTable tall caption={plural(packages.length, 'package')} rows={packages} rowKey={item => item.key} empty="No package was found." initialSort={{ id: 'origin', descending: false }} columns={[
        { id: 'name', header: 'Package', cell: item => <NodeButton id={item.key}>{visible(item.name)}</NodeButton>, sortValue: item => item.name },
        { id: 'origin', header: 'Status', cell: item => ORIGINS[origin(item)] ?? inWords(origin(item)), sortValue: item => String(Object.keys(ORIGINS).indexOf(origin(item))).padStart(2, '0') },
        { id: 'ecosystem', header: 'Ecosystem', cell: item => String(item.attributes.ecosystem ?? 'unknown'), sortValue: item => String(item.attributes.ecosystem ?? '') || null },
        { id: 'uses', header: 'Files importing it', numeric: true, cell: item => measured(item.metrics.importing_modules), sortValue: item => item.metrics.importing_modules ?? null },
      ]} /><Cut value={value} />
      {hosts.length ? <section className="stack-tight"><h3>Other hosts</h3><ul>{hosts.map(item => <li key={item.key}><code>{visible(String(item.attributes.host ?? item.name))}</code></li>)}</ul></section> : null}
      <Findings value={value} revision={revision} /></div>
  }}</ReadView>
}

export function DatabaseView({ revision }: Props) {
  const view = useView(revision, 'database')
  return <ReadView query={view} loading="Loading the tables…" errorTitle="The tables could not be read.">{value => {
    const coverage = record(value.coverage.database)
    const targets = (item: ArchNode) => value.edges.filter(edge => edge.kind === 'references_table' && edge.source_key === item.key).map(edge => edge.target_key ?? '')
    const uses = (item: ArchNode) => value.edges.filter(edge => edge.kind === 'uses_model' && edge.target_key === item.key).length
    const size = (item: unknown) => Array.isArray(item) ? item.length : null
    return <div className="stack">
      <p className="muted">From SQLAlchemy models and Alembic migrations, joined by table name. No database is read.</p>
      {strings(coverage.absence_gaps).length ? <aside className="gap-note" aria-label="Limits of this view"><p><strong>A missing table is not proof of absence.</strong></p><CodeList codes={strings(coverage.absence_gaps)} /></aside> : null}
      <DataTable caption={plural(value.nodes.length, 'table')} rows={value.nodes} rowKey={item => item.key} empty="No model or migration names a table." columns={[
        { id: 'name', header: 'Table', cell: item => <NodeButton id={item.key}>{visible(item.name)}</NodeButton>, sortValue: item => item.name },
        { id: 'models', header: 'Models', cell: item => (item.attributes.models as { model: string }[] | undefined)?.map(model => visible(model.model)).join(', ') || <span className="muted">none found</span> },
        { id: 'migrations', header: 'Migrations', numeric: true, cell: item => measured(size(item.attributes.migrations)), sortValue: item => size(item.attributes.migrations) },
        { id: 'uses', header: 'Files using the model', numeric: true, cell: item => uses(item), sortValue: uses },
        { id: 'refers', header: 'Refers to', cell: item => targets(item).map(label).join(', ') || <span className="muted">none found</span> },
      ]} /><Cut value={value} />
      {strings(coverage.not_covered).length ? <p className="muted">Not read: {strings(coverage.not_covered).join(', ')}.</p> : null}
      <Findings value={value} revision={revision} /></div>
  }}</ReadView>
}

export function RoutesView({ revision }: Props) {
  const view = useView(revision, 'frontend')
  return <ReadView query={view} loading="Loading the routes…" errorTitle="The routes could not be read.">{value => {
    const targets = new Map(value.edges.map(edge => [edge.source_key, edge.target_key]))
    const missing = strings(record(value.coverage.frontend_routes).not_covered)
    return <div className="stack">
      <p className="muted">From <code>&lt;Route&gt;</code> elements, with their parent routes joined.{missing.length ? ` Not read: ${missing.join(', ')}.` : ''}</p>
      <DataTable caption={plural(value.nodes.length, 'route')} rows={value.nodes} rowKey={item => item.key} empty="No route element was found." columns={[
        { id: 'path', header: 'Path', cell: item => item.attributes.full_path ? <code>{visible(String(item.attributes.full_path))}</code> : <span className="muted">not known</span>, sortValue: item => item.attributes.full_path ? String(item.attributes.full_path) : null },
        { id: 'element', header: 'Shows', cell: item => item.attributes.element ? <code>{visible(String(item.attributes.element))}</code> : <span className="muted">no element</span>, sortValue: item => item.attributes.element ? String(item.attributes.element) : null },
        { id: 'module', header: 'File', cell: item => targets.get(item.key) ? <NodeButton id={targets.get(item.key)!} /> : <span className="muted">not known</span>, sortValue: item => targets.get(item.key) ?? null },
      ]} /><Cut value={value} /><Findings value={value} revision={revision} /></div>
  }}</ReadView>
}

export function GroupsView({ revision }: Props) {
  const view = useView(revision, 'subsystems')
  return <ReadView query={view} loading="Loading the groups…" errorTitle="The groups could not be read.">{value => {
    const layers = value.nodes.filter(item => item.kind === 'layer_candidate')
    const slices = value.nodes.filter(item => item.kind === 'functional_slice')
    return <div className="stack">
      <p className="row"><TierMark tier="inferred" /><span className="muted">Worked out from imports, file names and requests. This is not a stated design.</span></p>
      <section className="stack-tight"><h3>Order between folders</h3>{layers.length ? layers.map(item => <article key={item.key} className="stack-tight"><h4>{visible(item.name)}</h4>
        <ol className="arch-layers">{(item.attributes.order as string[][] | undefined ?? []).map((rank, index) => <li key={index}><span className="row">{rank.map(key => <NodeButton key={key} id={key}>{shortLabel(key)}</NodeButton>)}</span></li>)}</ol>
        {(item.attributes.cyclic_groups as string[][] | undefined ?? []).map(group => <p key={group.join()} className="muted">{group.map(shortLabel).join(' and ')} use each other, so they have no order.</p>)}
        {(item.attributes.inversions as { from: string; to: string; count: number }[] | undefined ?? []).map(edge => <p key={`${edge.from}|${edge.to}`} className="muted">{label(edge.from)} uses {label(edge.to)} {plural(edge.count, 'time')}, against the usual direction for these names.</p>)}</article>) : <p>No folder shows a clear order.</p>}</section>
      <section className="stack-tight"><h3>Files that may belong to one feature</h3><DataTable caption={plural(slices.length, 'group')} rows={slices} rowKey={item => item.key} empty="No group was found." columns={[
        { id: 'name', header: 'Group', cell: item => <NodeButton id={item.key}>{visible(item.name)}</NodeButton>, sortValue: item => item.name },
        { id: 'own', header: 'Files only here', numeric: true, cell: item => measured(item.attributes.exclusive as number | null), sortValue: item => item.attributes.exclusive as number ?? null },
        { id: 'shared', header: 'Shared files', numeric: true, cell: item => measured(item.attributes.shared as number | null), sortValue: item => item.attributes.shared as number ?? null },
      ]} /><Disclosure label="How groups are made"><p>Files reached only from one endpoint or screen form a group. Calls inside files are not followed, so a group can miss files.</p></Disclosure></section>
      <Cut value={value} /><Findings value={value} revision={revision} /></div>
  }}</ReadView>
}
