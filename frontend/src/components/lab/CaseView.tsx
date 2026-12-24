import { useQuery } from '@tanstack/react-query'
import { getRunCase, listRunCases, type CaseRecord } from '../../api/lab'
import { AsyncView, DataTable, SelectField, StatusWord } from '../../ui'
import { CodeList, Disclosure } from '../evidence/Codes'
import { lineRange, measured } from '../evidence/format'
import { useAddress } from '../evidence/useExhibit'
import { visible } from '../evidence/visible'
import { labKey } from './labKeys'
import { measureName, tierOf, TIERS } from './labWords'
import { Steps } from './Steps'

/** File names are `<question>.<experiment>`. */
const split = (name: string) => { const dot = name.indexOf('.'); return dot < 0 ? [name, name] : [name.slice(0, dot), name.slice(dot + 1)] }

export function CaseView({ run }: { run: string }) {
  const [params, change] = useAddress()
  const name = params.get('case') ?? ''
  const list = useQuery({ queryKey: labKey('runs', run, 'cases'), queryFn: ({ signal }) => listRunCases(run, signal) })
  const record = useQuery({ queryKey: labKey('runs', run, 'cases', name), queryFn: ({ signal }) => getRunCase(run, name, signal), enabled: Boolean(name) })
  return <section className="stack-tight"><h3>One question</h3>
    <AsyncView query={list} loading="Loading the questions…" errorTitle="The questions of this run could not be read." empty={{ when: value => !value.cases.length, view: <p className="muted">The run stored no single questions.</p> }}>{({ cases }) =>
      <SelectField label="Question and experiment" className="lab-picker" value={name} onChange={event => change({ case: event.target.value })}><option value="">Choose one</option>
        {[...new Set(cases.map(item => split(item)[0]))].map(question => <optgroup key={question} label={question}>{cases.filter(item => split(item)[0] === question).map(item => <option key={item} value={item}>{split(item)[1]}</option>)}</optgroup>)}</SelectField>}</AsyncView>
    {name ? <AsyncView query={record} loading="Loading the question…" errorTitle="The record of this question could not be read.">{value => <Case value={value} />}</AsyncView> : null}
  </section>
}

function Case({ value }: { value: CaseRecord }) {
  if (value.outcome !== 'success') return <div className="gap-note"><p><StatusWord tone="fail">This attempt failed.</StatusWord> Nothing was measured.</p>{value.error ? <CodeList codes={[value.error]} /> : null}</div>
  const required = value.metrics_raw?.context
  const seen = value.observations?.context
  const scores = Object.entries(value.tiers ?? {}).flatMap(([tier, measures]) => Object.entries(measures).flatMap(([key, score]) => typeof score === 'number' ? [{ key: `${tier}:${key}`, score }] : []))
  return <>
    <dl className="record">
      <dt>Times</dt><dd>{value.timings_ms?.length ? value.timings_ms.map(time => measured(time, 0, ' ms')).join(', ') : 'not measured'}</dd>
      <dt>Required evidence</dt><dd>{required?.denominator ? <>{required.satisfied.length} of {required.denominator} delivered{required.missing.length ? <>. Missing: {required.missing.map(item => <code key={item}>{item} </code>)}</> : null}</> : 'None is defined for this question'}</dd>
      {value.targets_available === false ? <><dt>Limit</dt><dd><StatusWord tone="warn">The files that hold the answer were not in the index</StatusWord></dd></> : null}</dl>
    <section className="stack-tight"><h4>Delivered as context</h4>{!seen ? <p className="muted">It was not recorded.</p> : seen.length ? <ol>{seen.map((item, index) => <li key={index}><code>{visible(item.locator ?? 'No file recorded')}</code> <span className="muted">{lineRange(item.span?.start_line, item.span?.end_line)}</span></li>)}</ol> : <p>Nothing was delivered.</p>}</section>
    <section className="stack-tight"><h4>Steps</h4><Steps steps={value.steps ?? []} /></section>
    <Disclosure label="Every measure"><DataTable caption="Measures of this question" empty="Nothing was measured." rows={scores} rowKey={item => item.key} columns={[
      { id: 'measure', header: 'Measure', cell: item => measureName(item.key), sortValue: item => measureName(item.key) },
      { id: 'tier', header: 'Rests on', cell: item => TIERS[tierOf(item.key)] ?? tierOf(item.key), sortValue: item => tierOf(item.key) },
      { id: 'score', header: 'Value', numeric: true, cell: item => measured(item.score, 4), sortValue: item => item.score },
    ]} /></Disclosure>
  </>
}
