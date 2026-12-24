import type { FlowTrace } from '../../api/flow'
import { Cite } from '../evidence/Cite'
import { useExhibit } from '../evidence/useExhibit'
import { hopsById, stepNumbers } from './format'

/** A numbered link to one step of the trace. */
export function StepCite({ trace, id }: { trace: FlowTrace; id: string }) {
  const { open, show } = useExhibit('step')
  const step = trace.steps.find(item => item.id === id)
  if (!step) return null
  return <Cite number={stepNumbers(trace).get(id)!} target={{ locator: hopsById(trace).get(step.from)?.locator ?? 'the flow model', start: step.line }} open={open === id} onOpen={() => show(id)} />
}
