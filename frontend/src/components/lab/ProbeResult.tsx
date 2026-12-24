import type { LabItem, LabResult } from '../../api/lab'
import { DataTable, Panel, StatusWord } from '../../ui'
import { CodeList, Disclosure } from '../evidence/Codes'
import { measured, plural } from '../evidence/format'
import { visible } from '../evidence/visible'
import { itemKey } from './labKeys'
import { Steps } from './Steps'

const SHOWN = 10
const COMPARED = 20
type Named = { name: string; result: LabResult }

/** What BuildLens confirmed about the text a framework gave back. */
function Confirmed({ checks }: { checks: Record<string, unknown> }) {
  if (checks.native === true) return <p>The results come straight from BuildLens.</p>
  const count = (key: string) => typeof checks[key] === 'number' ? checks[key] : 0
  const confirmed = count('rebound_chunks') + count('verified_slices') + count('composite')
  const refused = count('rejected_anchors')
  return refused ? <p><StatusWord tone="warn">{plural(refused, 'text')} could not be found in the snapshot.</StatusWord> {confirmed} confirmed.</p>
    : <p><StatusWord tone="ok">Every returned text was found in the snapshot.</StatusWord></p>
}

export function ProbeResult({ name, result, column, open, onOpen }: Named & { column: number; open: string | null; onOpen: (ref: string) => void }) {
  const answer = result.answer as { model?: string; buildlens_validation?: { valid: boolean; problems?: string[] } } | null
  return <Panel title={name} className="lab-column lab-record-panel">
    <p><code>{result.pipeline}</code></p>
    <dl className="record"><dt>Time</dt><dd>{measured(result.timings.total_ms, 0, ' ms')}</dd>
      {result.verification.native === true ? null : <><dt>In the framework</dt><dd>{measured(result.timings.worker_ms, 0, ' ms')}</dd></>}</dl>
    <Confirmed checks={result.verification} />
    <section className="stack-tight"><h3>Found, best first</h3><Items items={result.ranked} column={column} open={open} onOpen={onOpen} /></section>
    <Disclosure label={`Delivered as context (${result.context.length})`}><Items items={result.context} column={column} open={open} onOpen={onOpen} /></Disclosure>
    <Disclosure label={`Steps (${result.steps.length})`}><Steps steps={result.steps} /></Disclosure>
    {answer ? <Disclosure label="Answer mechanics"><p>{answer.model ? <><code>{visible(answer.model)}</code>. </> : null}No model wrote an answer.</p>
      {answer.buildlens_validation ? answer.buildlens_validation.valid ? <StatusWord tone="ok">The citations passed the check.</StatusWord>
        : <><StatusWord tone="fail">The citations failed the check.</StatusWord><CodeList codes={answer.buildlens_validation.problems ?? []} /></> : <p>The citations were not checked.</p>}</Disclosure> : null}
  </Panel>
}

function Items({ items, column, open, onOpen }: { items: LabItem[]; column: number; open: string | null; onOpen: (ref: string) => void }) {
  if (!items.length) return <p className="muted">Nothing was returned.</p>
  return <><ol className="pick-list">{items.slice(0, SHOWN).map(item => { const key = itemKey(column, item.ref); return <li key={`${item.rank}-${item.ref}`}>
    <button type="button" className="pick" aria-current={open === key ? 'true' : undefined} onClick={() => onOpen(item.ref)}><span>{item.rank}</span><code>{visible(item.locator ?? 'No file recorded')}</code>
      {item.anchored ? null : <StatusWord tone="warn">not found in the snapshot</StatusWord>}</button></li> })}</ol>
    {items.length > SHOWN ? <p className="muted">The first {SHOWN} of {items.length} are listed.</p> : null}</>
}

/** The same evidence in every list, by rank. */
export function RankComparison({ results }: { results: Named[] }) {
  const identity = (item: LabItem) => item.chunk_id ?? (item.locator && item.span ? `${item.locator}:${item.span.start_offset}-${item.span.end_offset}` : null)
  const rows = new Map<string, { key: string; locator: string; ranks: (number | null)[] }>()
  let unplaced = 0
  results.forEach(({ result }, column) => result.ranked.slice(0, COMPARED).forEach(item => {
    const key = identity(item)
    if (!key) { unplaced += 1; return }
    const row = rows.get(key) ?? { key, locator: item.locator ?? 'No file recorded', ranks: results.map(() => null) }
    row.ranks[column] ??= item.rank
    rows.set(key, row)
  }))
  const list = [...rows.values()]
  const shared = list.filter(row => row.ranks.every(rank => rank !== null)).length
  return <Panel title="Where they agree" className="lab-record-panel"><p>{shared} of {plural(list.length, 'result')} {shared === 1 ? 'is' : 'are'} in every list. The top {COMPARED} of each are compared. Results count as the same only when they are the same piece of text.{unplaced ? ` ${plural(unplaced, 'result')} could not be found in the snapshot and ${unplaced === 1 ? 'is' : 'are'} not compared.` : ''}</p>
    <DataTable caption="Rank in each experiment" tall empty="No result can be compared." rows={list} rowKey={row => row.key} columns={[
      { id: 'evidence', header: 'Evidence', cell: row => <code>{visible(row.locator)}</code>, sortValue: row => row.locator },
      ...results.map(({ name }, column) => ({ id: `rank-${column}`, header: name, numeric: true, cell: (row: typeof list[number]) => row.ranks[column] ?? 'not in it', sortValue: (row: typeof list[number]) => row.ranks[column] })),
    ]} /></Panel>
}
