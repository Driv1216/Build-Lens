import type { ReactNode } from 'react'
import { getApiView, type ApiBranch, type ArchNode } from '../../api/architecture'
import { Button, DataTable, SelectField, StatusWord, type Tone } from '../../ui'
import { codeSentence } from '../evidence/codeText'
import { measured, plural, sentence, words } from '../evidence/format'
import { ReadView } from '../evidence/ReadView'
import { useAddress } from '../evidence/useExhibit'
import { visible } from '../evidence/visible'
import { NodeButton } from './EdgeRows'
import { useItems } from './useItems'
import { useArch } from './useScope'
import type { Item } from './words'

const OUTCOMES: Record<string, { tone: Tone; text: string }> = {
  conditional_candidate: { tone: 'none', text: 'Fits one endpoint' }, ambiguous: { tone: 'warn', text: 'Fits several endpoints' },
  method_mismatch: { tone: 'warn', text: 'Path fits, method does not' }, method_unknown: { tone: 'warn', text: 'Path fits, method unknown' },
  no_candidate: { tone: 'warn', text: 'Fits no endpoint' }, external_destination: { tone: 'none', text: 'Goes to another host' },
  opaque_origin: { tone: 'warn', text: 'Base address unknown' }, opaque_path: { tone: 'warn', text: 'Path unknown' },
}
type EndpointPath = { path: string | null; reasons: string[]; conditions: string[] }
type Coverage = { endpoints?: { total?: number; with_full_path?: number }; unrecognized_clients?: number }
type Branch = { item: Item; branch: ApiBranch; client: ArchNode; first: boolean }

const branchesOf = (client: ArchNode): Branch[] => (client.attributes.branches as ApiBranch[] ?? []).map((branch, index) => ({
  branch, client, first: index === 0,
  item: {
    id: `request:${client.key}:${index}`, evidence: client.evidence, module: client.locator ? `module:${client.locator}` : undefined, line: typeof client.attributes.line === 'number' ? client.attributes.line : undefined,
    tier: branch.candidates.length ? 'inferred' : branch.outcome === 'external_destination' ? 'derived' : 'unknown',
    statement: `${String(client.attributes.method ?? 'A request')} ${visible(branch.display)}: ${(OUTCOMES[branch.outcome]?.text ?? words(branch.outcome)).toLowerCase()}`, gaps: [...branch.conditions, ...branch.reasons],
  },
}))

/** Requests matched to endpoints by their written address. A match is a candidate, never a call. */
export function ApiView({ revision }: { revision: string }) {
  const [params, change] = useAddress()
  const outcome = params.get('outcome') ?? ''
  const offset = Math.max(0, Number(params.get('offset')) || 0)
  const api = useArch(revision, ['api', outcome, offset], (project, snapshot, signal) => getApiView(project, snapshot, outcome, offset, signal))
  const rows = api.data?.clients.flatMap(branchesOf) ?? []
  const { cite, exhibit } = useItems(rows.map(row => row.item), revision, api.data?.freshness_reasons ?? [])
  return <ReadView query={api} loading="Loading the API map…" errorTitle="The API map could not be read.">{value => {
    const coverage = value.coverage as Coverage
    const endpoints = new Map(value.endpoints.map(item => [item.key, item]))
    return <div className="stack">
      <p className="muted">Requests are matched to endpoints by the address written in the code. A match shows what a request could reach, not that it is ever sent. The matching has not been independently evaluated.</p>
      <dl className="record"><dt>Endpoints</dt><dd>{measured(coverage.endpoints?.total ?? value.endpoints_total)}, {measured(coverage.endpoints?.with_full_path)} with a full path</dd>
        <dt>Requests</dt><dd>{value.clients_total.toLocaleString()}</dd><dt>Unknown clients</dt><dd>{measured(coverage.unrecognized_clients)}</dd></dl>
      <section className="stack-tight"><h3>Requests</h3>
        <div className="controls"><SelectField label="Result" value={outcome} onChange={event => change({ outcome: event.target.value || null, offset: null, evidence: null }, { replace: true })}><option value="">All</option>
          {Object.entries(value.outcome_counts).map(([key, count]) => <option key={key} value={key}>{OUTCOMES[key]?.text ?? sentence(key)} ({count})</option>)}</SelectField></div>
        {rows.length ? <ol className="statements">{rows.map(row => <Request key={row.item.id} row={row} endpoints={endpoints} cite={cite(row.item)} />)}</ol> : <p>{value.clients_total ? 'No request has this result.' : 'No request with a readable address was found.'}</p>}
        {value.clients_total > value.clients.length ? <div className="row"><Button disabled={value.offset === 0} onClick={() => change({ offset: value.offset > value.limit ? String(value.offset - value.limit) : null, evidence: null })}>Earlier</Button>
          <Button disabled={value.offset + value.clients.length >= value.clients_total} onClick={() => change({ offset: String(value.offset + value.limit), evidence: null })}>Later</Button>
          <span className="muted">{value.offset + 1}–{value.offset + value.clients.length} of {value.clients_total.toLocaleString()} places in the code</span></div> : null}</section>
      <DataTable tall caption={plural(value.endpoints_total, 'endpoint')} rows={value.endpoints} rowKey={item => item.key} empty="No endpoint was found." columns={[
        { id: 'method', header: 'Method', cell: item => (item.attributes.methods as string[] | undefined)?.join(', ') || 'unknown', sortValue: item => (item.attributes.methods as string[] | undefined)?.join() || null },
        { id: 'path', header: 'Path', cell: item => <Paths item={item} />, sortValue: item => (item.attributes.paths as EndpointPath[] | undefined)?.[0]?.path ?? null },
        { id: 'handler', header: 'Function', cell: item => <NodeButton id={item.key}>{visible(String(item.attributes.function ?? item.name))}</NodeButton>, sortValue: item => String(item.attributes.function ?? item.name) },
      ]} />
      {value.destinations.length ? <section className="stack-tight"><h3>Other hosts</h3><p className="muted">Outside this repository. Who runs them is not known, so requests to them are never matched here.</p>
        <ul>{value.destinations.map(item => <li key={item.key}><code>{visible(String(item.attributes.host ?? item.name))}</code></li>)}</ul></section> : null}
      {exhibit}</div>
  }}</ReadView>
}

function Paths({ item }: { item: ArchNode }) {
  const paths = item.attributes.paths as EndpointPath[] | undefined
  const reasons = item.attributes.reasons as string[] | undefined
  if (!paths?.length) return <span className="muted">Not known. {reasons?.[0] ? codeSentence(reasons[0]) : ''}</span>
  return <>{paths.map((path, index) => path.path === null ? <p key={index} className="muted">Not known. {path.reasons[0] ? codeSentence(path.reasons[0]) : ''}</p> : <p key={index}><code>{visible(path.path)}</code></p>)}</>
}

function Request({ row: { branch, client, first }, endpoints, cite }: { row: Branch; endpoints: Map<string, ArchNode>; cite: ReactNode }) {
  const result = OUTCOMES[branch.outcome] ?? { tone: 'warn' as const, text: sentence(branch.outcome) }
  return <li className="arch-row"><div className="statement-line"><p><strong>{String(client.attributes.method ?? 'Method unknown')}</strong> <code>{visible(branch.display)}</code></p>{cite}</div>
    <p className="row"><StatusWord tone={result.tone}>{result.text}</StatusWord>{branch.candidates.map(key => <NodeButton key={key} id={key}>{endpoints.has(key) ? visible(String(endpoints.get(key)!.attributes.function ?? endpoints.get(key)!.name)) : undefined}</NodeButton>)}</p>
    <p className="statement-meta"><span>{visible(client.locator ?? 'file unknown')}{client.attributes.line ? `, line ${String(client.attributes.line)}` : ''}</span>{first ? null : <span>Another possible address of the same request</span>}{branch.reasons[0] ?? branch.conditions[0] ? <span>{codeSentence(branch.reasons[0] ?? branch.conditions[0])}</span> : null}</p></li>
}
