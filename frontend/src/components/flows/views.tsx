import { useMemo } from 'react'
import type { FlowTrace, TraceHop, TraceStep } from '../../api/flow'
import { DataTable, MarginRow, StatusWord, TierMark } from '../../ui'
import { codeSentence, inWords } from '../evidence/codeText'
import { plural, sentence } from '../evidence/format'
import { useExhibit } from '../evidence/useExhibit'
import { visible } from '../evidence/visible'
import { conditionText, FEASIBILITY_SHORT, hopsById, laneName, laneOrder, reachabilityShort, relation, stepNumbers } from './format'
import { laneLayout } from './lanes'
import { StepCite } from './StepCite'

type Props = { trace: FlowTrace }

/** What sets a step apart from an ordinary one. Colour never carries it alone. */
function Marks({ step }: { step: TraceStep }) {
  const reach = reachabilityShort(step.reachability.verdict)
  const feasible = FEASIBILITY_SHORT[step.feasibility.verdict]
  return <>
    {reach ? <StatusWord tone="warn">{reach}</StatusWord> : null}
    {feasible ? <StatusWord tone={step.feasibility.verdict === 'refuted_in_fragment' ? 'fail' : 'warn'}>{feasible}</StatusWord> : null}
    {step.segment || step.candidate ? <StatusWord tone="warn">One of several targets</StatusWord> : null}
    {step.body_runs === false ? <span>Its body does not run here</span> : null}
    {step.cycle_ref ? <span>Returns to a step above</span> : step.shared ? <span>Already shown above</span> : null}
  </>
}

export function Outline({ trace, hideRefuted }: Props & { hideRefuted: boolean }) {
  const hops = useMemo(() => hopsById(trace), [trace])
  const steps = hideRefuted ? trace.steps.filter(step => step.feasibility.verdict !== 'refuted_in_fragment') : trace.steps
  const hidden = trace.steps.length - steps.length
  if (!trace.steps.length) return <p>{trace.direction === 'backward' ? 'No caller was found within the limits.' : 'This entry leads to no further step within the limits.'}</p>
  return <div className="stack">
    <p className="muted">Steps are reachable in the code model and their conditions agree, unless marked.{hidden ? ` ${plural(hidden, 'step is', 'steps are')} hidden by the filter.` : ''}</p>
    <ol className="statements">{steps.map(step => {
      const conditions = step.resolution.conditions.filter(code => !trace.caveats.includes(code))
      return <MarginRow as="li" key={step.id} margin={<TierMark tier={step.resolution.tier} />}>
        <div className="trace-step" style={{ '--depth': Math.min(hops.get(step.from)?.depth ?? 0, 8) } as React.CSSProperties}>
          <div className="statement-line"><p><span className="muted">{sentence(relation(step.relation))}</span> <strong>{target(step, hops)}</strong></p><StepCite trace={trace} id={step.id} /></div>
          <p className="statement-meta"><Marks step={step} />{step.lane === 'main' ? null : <span>Lane {laneName(step.lane)}</span>}
            {conditions.length ? <span>{codeSentence(conditions[0])}{conditions.length > 1 ? ` ${plural(conditions.length - 1, 'more condition')}.` : ''}</span> : null}</p>
        </div>
      </MarginRow>
    })}</ol>
  </div>
}

function target(step: TraceStep, hops: Map<string, TraceHop>): string {
  const to = step.to ? hops.get(step.to) : undefined
  return to ? visible(to.label ?? to.node) : step.relation === 'unresolved' ? 'unknown target' : 'no recorded target'
}

/** One band per scheduler. Position shows distance from the entry, never time. */
export function Lanes({ trace }: Props) {
  const { open, show } = useExhibit('step')
  const hops = useMemo(() => hopsById(trace), [trace])
  const layout = useMemo(() => laneLayout(trace), [trace])
  const numbers = useMemo(() => stepNumbers(trace), [trace])
  return <div className="stack">
    <p className="muted">Position shows how many calls away from the entry something is. It does not show time.</p>
    <div className="diagram" tabIndex={0} role="region" aria-label="Lane diagram"><svg role="img" aria-label="Lanes of this trace. The same steps are listed below." width={layout.width} height={layout.height}>
      {layout.lanes.map(lane => <g key={lane.id}>
        <line x1={0} x2={layout.width} y1={lane.y + lane.height} y2={lane.y + lane.height} className="lane-rule" />
        <text x={4} y={lane.y + 20}>{laneName(lane.id).slice(0, 20)}</text>
      </g>)}
      {layout.edges.map(({ step, from, to }) => <line key={step.id} x1={from.x} y1={from.y} x2={to.x} y2={to.y}
        className={`lane-edge tier-edge-${step.resolution.tier}${step.feasibility.verdict === 'refuted_in_fragment' ? ' is-refuted' : ''}`} />)}
      {[...layout.places].map(([id, place]) => {
        const step = place.step
        return <g key={id} className={`lane-hop${step && open === step ? ' is-open' : ''}${step ? ' is-link' : ''}`} onClick={() => { if (step) show(step) }}>
          <circle cx={place.x} cy={place.y} r={13} /><text x={place.x} y={place.y + 4} textAnchor="middle">{step ? numbers.get(step) : '●'}</text>
          <title>{visible(hops.get(id)?.label ?? id)}</title></g>
      })}
    </svg></div>
    {layout.lanes.map(lane => <section key={lane.id} className="stack-tight"><h3>{laneName(lane.id)}</h3><p className="muted">{laneOrder(lane.order)}</p>
      <ul className="lane-list">{trace.hops.filter(hop => hop.lane === lane.id).map(hop => {
        const step = layout.places.get(hop.id)?.step
        return <li key={hop.id}><span>{visible(hop.label ?? hop.node)}</span> <span className="muted">{hop.layer}</span> {step ? <StepCite trace={trace} id={step} /> : <span className="muted">Start</span>}</li>
      })}</ul></section>)}
  </div>
}

/** How requests on this trace end, what the client does next, and what happens to the database. */
export function Responses({ trace }: Props) {
  const hops = useMemo(() => hopsById(trace), [trace])
  const outcomes = trace.hops.filter(hop => hop.kind === 'response_outcome')
  return <div className="stack">
    {outcomes.length ? <DataTable caption="HTTP responses on this trace" rows={outcomes} rowKey={hop => hop.id} empty="" columns={[
      { id: 'outcome', header: 'Response', cell: hop => <strong>{visible(hop.label ?? 'unknown')}</strong>, sortValue: hop => hop.label },
      { id: 'reached', header: 'Reached by', cell: hop => <span className="row">{trace.steps.filter(step => step.to === hop.id && ['exits_with', 'raises_to'].includes(step.relation)).map(step => <StepCite key={step.id} trace={trace} id={step.id} />)}</span> },
      { id: 'client', header: 'Client continues', cell: hop => {
        const next = trace.steps.filter(step => step.from === hop.id && step.relation === 'responds')
        return next.length ? next.map(step => <span className="row" key={step.id}>{typeof step.attributes.continuation === 'string' ? sentence(step.attributes.continuation) : 'Not recorded how'} at {visible((step.to && hops.get(step.to)?.label) || 'an unknown place')} <StepCite trace={trace} id={step.id} /></span>) : <span className="muted">Not on this trace</span>
      } },
    ]} /> : <p>No HTTP response is on this trace.</p>}
    <section className="stack-tight"><h3>Database writes</h3>
      {trace.effects.length ? <ul className="statements">{trace.effects.map(effect => <li key={effect.step} className="effect">
        <div className="statement-line"><p><strong>{sentence(effect.class)}</strong> on {effect.tables.length ? effect.tables.map((table, index) => <span key={table}>{index ? ', ' : ''}<code>{visible(table.replace(/^db_table:/, ''))}</code></span>) : 'an unknown table'}. {sentence(effect.claim)}.</p><StepCite trace={trace} id={effect.step} /></div>
        <p className="statement-meta"><span>{sentence(effect.state)}</span>
          {effect.commit_position ? effect.commit_position.code === 'COMMIT_AFTER_RESPONSE_SENT' ? <StatusWord tone="warn">The client may see success before the commit</StatusWord> : <span>{inWords(effect.commit_position.code)}</span> : null}
          {effect.conditions.map(code => <span key={code}>{codeSentence(code)}</span>)}</p>
      </li>)}</ul> : <p>No write to a database is on this trace.</p>}
    </section>
  </div>
}

export function Conditions({ trace }: Props) {
  const hops = useMemo(() => hopsById(trace), [trace])
  const guarded = trace.steps.filter(step => step.path_condition.terms.length > 0 && !step.shared)
  if (!guarded.length) return <p>No step on this trace depends on a condition.</p>
  return <div className="stack">
    <p className="muted">What must hold from the entry to each step. A condition that cannot be read is never used to rule a step out.</p>
    <ul className="statements">{guarded.map(step => <li key={step.id} className="effect">
      <div className="statement-line"><p><span className="muted">{sentence(relation(step.relation))}</span> <strong>{target(step, hops)}</strong></p><StepCite trace={trace} id={step.id} /></div>
      <p>Only if {conditionText(step.path_condition.terms)}{step.path_condition.approximate ? ' (approximate)' : ''}.</p>
      <p className="statement-meta"><Marks step={step} /></p>
    </li>)}</ul>
  </div>
}
