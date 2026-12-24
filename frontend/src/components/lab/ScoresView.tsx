import { useMemo } from 'react'
import type { Comparison, MetricCell, Scores } from '../../api/lab'
import { DataTable, SelectField, Verdict, type Column } from '../../ui'
import { measured, plural, sentence } from '../evidence/format'
import { useAddress } from '../evidence/useExhibit'
import { Bar } from './Bar'
import { CaseView } from './CaseView'
import { measureName, RUN_STATUS, tierOf, TIERS } from './labWords'

const FIRST = 'span:context_coverage'
type Row = { pipeline: string; cell: MetricCell | null; middle: number | null; slow: number | null }

export function ScoresView({ run, scores }: { run: string; scores: Scores }) {
  const [params, change] = useAddress()
  const { matched } = scores.summary
  const all = params.get('cases') === 'all' || !matched
  const means = all ? scores.summary.means : matched.means
  const measures = useMemo(() => [...new Set(Object.values(scores.summary.means).flatMap(item => Object.keys(item)))].sort(), [scores])
  const metric = measures.includes(params.get('metric') ?? '') ? params.get('metric')! : measures.includes(FIRST) ? FIRST : measures[0]
  const pipelines = Object.keys(scores.summary.means)
  const rows: Row[] = pipelines.map(pipeline => ({ pipeline, cell: means[pipeline]?.[metric] ?? null, middle: scores.summary.latency[pipeline]?.p50_ms ?? null, slow: scores.summary.latency[pipeline]?.p95_ms ?? null }))
  const top = Math.max(1, ...rows.flatMap(row => row.cell ? [row.cell.mean] : []))
  const missing = rows.filter(row => !row.cell).length
  const status = RUN_STATUS[scores.status] ?? { tone: 'warn' as const, text: sentence(scores.status), reason: 'The run did not say that it finished.' }
  const failed = scores.counts?.error ?? null
  const columns: Column<Row>[] = [
    { id: 'pipeline', header: 'Experiment', cell: row => row.pipeline, sortValue: row => row.pipeline },
    { id: 'value', header: measureName(metric ?? ''), cell: row => row.cell ? <span className="lab-measure"><span className="numeric">{row.cell.mean.toFixed(4)}</span><Bar value={row.cell.mean} of={top} /></span> : <span className="muted">not measured</span>, sortValue: row => row.cell?.mean ?? null },
    { id: 'n', header: 'Questions', numeric: true, cell: row => row.cell ? row.cell.n : 'not measured', sortValue: row => row.cell?.n ?? null },
    { id: 'middle', header: 'Middle time', numeric: true, cell: row => measured(row.middle, 0, ' ms'), sortValue: row => row.middle },
    { id: 'slow', header: 'Slow time (95%)', numeric: true, cell: row => measured(row.slow, 0, ' ms'), sortValue: row => row.slow },
  ]
  if (!metric) return <p>The run stored no measurements.</p>
  return <>
    <Verdict tone={failed && status.tone === 'ok' ? 'warn' : status.tone} status={status.text} gaps={failed ?? 0}
      reason={<>{status.reason} {scores.counts?.success === undefined ? 'How many attempts worked is not recorded.' : `${plural(scores.counts.success, 'attempt')} worked, ${failed ?? 'an unknown number'} failed.`}</>}>
      <p className="muted">Questions from <code>{scores.dataset.id}</code>, version {scores.dataset.version}. Review: {sentence(scores.dataset.review_status).toLowerCase()}.</p></Verdict>
    <div className="lab-fields">
      <SelectField label="Measure" className="wide" value={metric} onChange={event => change({ metric: event.target.value }, { replace: true })}>{[...new Set(measures.map(tierOf))].map(tier => <optgroup key={tier} label={TIERS[tier] ?? sentence(tier)}>
        {measures.filter(item => tierOf(item) === tier).map(item => <option key={item} value={item}>{measureName(item)}</option>)}</optgroup>)}</SelectField>
      <SelectField label="Questions" value={all ? 'all' : 'matched'} disabled={!matched} hint={matched ? undefined : 'The run did not record which questions are shared.'} onChange={event => change({ cases: event.target.value === 'all' ? 'all' : null }, { replace: true })}>
        <option value="matched">{matched ? `The ${matched.cases.length} every experiment could answer` : 'Shared by every experiment'}</option><option value="all">All questions</option></SelectField>
    </div>
    <p><strong>{TIERS[tierOf(metric)] ?? sentence(tierOf(metric))}.</strong> <span className="muted">{scores.tiers[tierOf(metric)] ?? 'The run does not say what this measure rests on.'}</span></p>
    <DataTable caption={`${measureName(metric)}, by experiment`} columns={columns} rows={rows} rowKey={row => row.pipeline} empty="No experiment was measured." />
    <p className="muted">Times cover all questions.{missing ? ` ${plural(missing, 'experiment')} ${missing === 1 ? 'has' : 'have'} no value for this measure${tierOf(metric) === 'approved' ? ', because only pieces cut by BuildLens can be judged' : ''}.` : ''}{all && matched ? ' Experiments may have answered different questions, so compare them with care.' : ''}</p>
    <Comparisons items={scores.comparisons.filter(item => item.metric === metric)} />
    <CaseView run={run} />
  </>
}

function Comparisons({ items }: { items: Comparison[] }) {
  if (!items.length) return null
  const signed = (value: number) => `${value > 0 ? '+' : ''}${value.toFixed(4)}`
  return <section className="stack-tight"><h3>Compared with {items[0].baseline}</h3><p className="muted">Question by question, over all questions. The range describes these questions. It is not a test of significance.</p>
    <DataTable caption={`Difference from ${items[0].baseline}`} rows={items} rowKey={item => item.candidate} empty="Nothing was compared." columns={[
      { id: 'candidate', header: 'Experiment', cell: item => item.candidate, sortValue: item => item.candidate },
      { id: 'delta', header: 'Mean difference', numeric: true, cell: item => signed(item.mean_delta), sortValue: item => item.mean_delta },
      { id: 'range', header: '95% range', numeric: true, cell: item => `${signed(item.bootstrap_95[0])} to ${signed(item.bootstrap_95[1])}` },
      { id: 'counts', header: 'Better, worse, same', numeric: true, cell: item => `${item.wins}, ${item.losses}, ${item.ties}`, sortValue: item => item.wins - item.losses },
      { id: 'n', header: 'Questions', numeric: true, cell: item => item.n, sortValue: item => item.n },
    ]} /></section>
}
