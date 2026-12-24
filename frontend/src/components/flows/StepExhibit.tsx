import { useQuery } from '@tanstack/react-query'
import type { FlowTrace, TraceStep } from '../../api/flow'
import { errorMessage } from '../../api/http'
import { keys } from '../../api/keys'
import { getEntity } from '../../api/semantic'
import { useProject } from '../../project/context'
import { CodeList, Disclosure } from '../evidence/Codes'
import { excerpt } from '../evidence/excerpt'
import { Exhibit, type ExhibitSource } from '../evidence/Exhibit'
import { plural, sentence } from '../evidence/format'
import { TIER_BASIS } from '../evidence/tiers'
import { visible } from '../evidence/visible'
import { conditionText, FEASIBILITY_TEXT, GAP_TEXT, hopsById, REACHABILITY_TEXT, relation, stepNumbers } from './format'

/** One step's four verdicts, kept apart, over the stored source of the function it starts in. */
export function StepExhibit({ trace, step, onClose }: { trace: FlowTrace; step: TraceStep; onClose: () => void }) {
  const { projectId, snapshotId } = useProject()
  const hops = hopsById(trace)
  const from = hops.get(step.from)
  const to = step.to ? hops.get(step.to) : undefined
  const entity = from?.identity ? `symbol:${from.identity}` : null
  const detail = useQuery({
    queryKey: keys.analysis(projectId, snapshotId, 'entity', entity), enabled: entity !== null,
    queryFn: ({ signal }) => getEntity(projectId, snapshotId, entity!, signal),
  })
  const line = step.line ?? null
  const source: ExhibitSource = { locator: from?.locator ?? 'the flow model', start: line, missing: entity === null
    ? 'This step starts in a module, a browser callback or a framework, which has no stored declaration.'
    : detail.error ? errorMessage(detail.error) : detail.isPending ? 'Loading the source…' : 'The stored source does not contain this line.' }
  const part = detail.data?.evidence.find(chunk => chunk.verified !== false && chunk.content !== null && (line === null || (chunk.start_line <= line && line <= chunk.end_line)))
  if (part) {
    const at = line ?? part.start_line
    Object.assign(source, { start: at, cited: line === null ? undefined : new Set([line]), ...excerpt(part.content!, part.start_line, at, line === null ? Math.min(part.end_line, at + 8) : at) })
  }
  const gaps = [...step.resolution.conditions, ...trace.gaps.filter(gap => gap.step === step.id).flatMap(gap => gap.reasons?.length ? gap.reasons : [`${GAP_TEXT[gap.kind ?? ''] ?? sentence(gap.kind ?? 'gap')}.`])]
  const conditions = conditionText(step.path_condition.terms)
  return <Exhibit id={step.id} title={`Exhibit ${stepNumbers(trace).get(step.id)}`} tier={step.resolution.tier} basis={TIER_BASIS[step.resolution.tier]}
    statement={<p>{visible(from?.label ?? 'Unknown')} <span className="muted">{relation(step.relation)}</span> <strong>{visible(to?.label ?? 'an unknown target')}</strong></p>}
    source={source} reasons={trace.freshness_reasons} gaps={gaps} onClose={onClose}>
    <section className="exhibit-part"><h3>Can it happen?</h3>
      <dl className="record">
        <dt>Reachable</dt><dd>{REACHABILITY_TEXT[step.reachability.verdict] ?? sentence(step.reachability.verdict)}.</dd>
        <dt>Only if</dt><dd>{conditions ? `${conditions}${step.path_condition.approximate ? ' (approximate)' : ''}.` : 'No condition from the entry to here.'}</dd>
        <dt>Conditions</dt><dd>{FEASIBILITY_TEXT[step.feasibility.verdict] ?? sentence(step.feasibility.verdict)}.</dd>
      </dl>
      <p className="muted">This is a path in the code, not a recorded run.</p>
      {step.feasibility.assumptions.length ? <Disclosure label="Assumed when comparing conditions"><CodeList codes={step.feasibility.assumptions} /></Disclosure> : null}
    </section>
    <Disclosure label="Identifiers"><dl className="record">
      <dt>Step</dt><dd><code>{step.id}</code></dd><dt>Rule</dt><dd><code>{visible(step.resolution.rule)}</code></dd><dt>Edge</dt><dd><code>{visible(step.edge)}</code></dd><dt>Verified rows</dt><dd>{plural(step.evidence.length, 'item')}</dd></dl>
      {Object.keys(step.attributes).length ? <pre tabIndex={0} role="region" aria-label="Recorded attributes">{visible(JSON.stringify(step.attributes, null, 2))}</pre> : null}</Disclosure>
  </Exhibit>
}
