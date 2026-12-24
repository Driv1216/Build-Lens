import type { LabStep } from '../../api/lab'
import { measured } from '../evidence/format'
import { visible } from '../evidence/visible'
import { Bar } from './Bar'

const SHOWN = 60
/** BuildLens times its own pipeline as a whole. The parts are recorded with a 0 that is not a time. */
const timed = (step: LabStep) => !(step.duration_ms === 0 && step.framework_event.startsWith('buildlens.'))

/** Every step with its share of the longest one. Steps can contain each other, so they are not added up. */
export function Steps({ steps }: { steps: readonly LabStep[] }) {
  if (!steps.length) return <p className="muted">No steps were recorded.</p>
  const longest = Math.max(...steps.map(step => step.duration_ms))
  return <><ol className="lab-steps">{steps.slice(0, SHOWN).map((step, index) => <li key={`${step.seq}-${index}`} className={step.parent === null ? undefined : 'lab-inner'}>
    <span>{visible(step.name)} <span className="pick-kind">{step.kind}</span></span>
    <span className="numeric">{timed(step) ? measured(step.duration_ms, 1, ' ms') : 'not timed'}</span>
    {timed(step) ? <Bar value={step.duration_ms} of={longest} /> : null}</li>)}</ol>
    {steps.length > SHOWN ? <p className="muted">The first {SHOWN} of {steps.length} steps are listed.</p> : null}</>
}
