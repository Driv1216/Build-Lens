import type { Atom, EntryKind, Feasibility, FlowTrace, TraceHop } from '../../api/flow'
import { inWords } from '../evidence/codeText'
import { sentence } from '../evidence/format'
import { visible } from '../evidence/visible'

/** Neutral wording per relation: a structural step is never described as an execution, and
 * scheduling ("registers") is kept apart from running ("invokes"). */
export const RELATION_TEXT: Record<string, string> = {
  enters: 'enters',
  invokes: 'invokes',
  awaits: 'awaits',
  invokes_until_first_await: 'runs until its first await',
  creates_coroutine: 'creates a coroutine (body does not run)',
  creates_generator: 'creates a generator (body does not run)',
  creates_async_generator: 'creates an async generator (body does not run)',
  iterates: 'iterates the generator',
  resumes: 'resumes the generator',
  throws_into: 'throws into the generator',
  registers: 'registers (runs later)',
  continues_with: 'continues with',
  invokes_callback: 'hands over a callback',
  dispatch_candidate: 'override candidate',
  injects: 'injects dependency',
  issues_request: 'issues a request',
  calls_endpoint: 'may reach endpoint',
  handled_by: 'handled by',
  exits_with: 'may exit with',
  raises_to: 'raises to',
  response_boundary: 'response boundary',
  responds: 'response continues at',
  performs: 'database operation',
  on_table: 'on table',
  in_transaction: 'inside transaction',
  schedules_render: 'schedules a render (may bail out)',
  may_rerun_effect: 'may re-run effect',
  may_refetch: 'may refetch queries',
  navigates: 'navigates',
  crosses_boundary: 'crosses into',
  constructs: 'constructs',
  unresolved: 'calls something unknown',
}

export const FEASIBILITY_TEXT: Record<Feasibility, string> = {
  refuted_in_fragment: 'The conditions contradict each other, so this path cannot happen',
  consistent_in_fragment: 'The conditions that could be compared do not contradict each other',
  undetermined: 'Not determined, because a condition could not be read',
}
/** Short forms, for the rows that differ from the ordinary case. */
export const FEASIBILITY_SHORT: Partial<Record<Feasibility, string>> = {
  refuted_in_fragment: 'Conditions contradict',
  undetermined: 'Conditions not determined',
}

export const REACHABILITY_TEXT: Record<string, string> = {
  reachable_in_model: 'Reachable in the code model',
  unreachable_static: 'No path in the function leads here',
  unreachable_after_non_returning_call: 'After a call that never returns',
  reachable_if_raises: 'Only if something raises',
  scope_reached: 'The function is reached',
}
const ORDINARY = new Set(['reachable_in_model', 'scope_reached'])
export const reachabilityShort = (verdict: string) => ORDINARY.has(verdict) ? null : REACHABILITY_TEXT[verdict] ?? sentence(verdict)

export const STATUS_TEXT: Record<string, { tone: 'ok' | 'warn'; text: string }> = {
  complete: { tone: 'ok', text: 'Complete within its limits' },
  incomplete_evidence: { tone: 'warn', text: 'Incomplete: some calls could not be followed' },
  truncated_depth: { tone: 'warn', text: 'Stopped at the depth limit' },
  truncated_limit: { tone: 'warn', text: 'Stopped at the size limit' },
  deadline: { tone: 'warn', text: 'Stopped at the time limit' },
}

export const GAP_TEXT: Record<string, string> = {
  unresolved_callsite: 'A call could not be followed',
  truncated_scope: 'A function is too large to be analysed fully',
  opaque_function: 'A function has no readable body',
}

export const ENTRY_KINDS: Record<EntryKind, string> = {
  http_endpoint: 'HTTP endpoints', dom_event: 'Browser events', effect: 'React effects', cli_command: 'Commands', asyncio_run: 'asyncio.run calls', module: 'Modules',
}

export const laneName = (lane: string) => lane === 'main' ? 'Main' : visible(lane)
export const laneOrder = (order: string) => order === 'ORDER_NOT_DETERMINED' ? 'Order against the other lanes is not known.'
  : order === 'SEQUENTIAL_BY_CFG_WITHIN_A_SCOPE' ? 'In control-flow order within each function.' : inWords(order)

/** Steps are numbered in walk order everywhere, so a number means the same step on every tab. */
export const stepNumbers = (trace: FlowTrace) => new Map(trace.steps.map((step, index) => [step.id, index + 1]))

export function hopsById(trace: FlowTrace): Map<string, TraceHop> {
  return new Map(trace.hops.map(hop => [hop.id, hop]))
}

export function relation(value: string): string {
  return RELATION_TEXT[value] ?? value.replaceAll('_', ' ')
}

export function shown(value: string | null | undefined): string {
  return visible(value ?? '')
}

export function atomText(atom: Atom): string {
  const name = atom.var ? visible(atom.var.name) : null
  const polarity = atom.value ? '' : 'not '
  switch (atom.op) {
    case 'nullish': return `${name} is ${polarity}null/None`
    case 'truthy': return `${name} is ${polarity}truthy`
    case 'eq': return `${name} ${atom.value ? '==' : '!='} ${literal(atom.lit)}`
    case 'typeof': return `typeof ${name} ${atom.value ? '===' : '!=='} "${visible(atom.typeof ?? '')}"`
    case 'const': return `constant is ${polarity}truthy`
    default: return `a condition that cannot be read is ${atom.value ? 'true' : 'false'}`
  }
}

function literal(value: unknown[] | undefined): string {
  if (!value || value.length === 0) return '?'
  const [type, ...rest] = value
  if (type === 'none' || type === 'undefined') return String(type)
  if (type === 'str' || type === 'bytes') return `a ${type} of length ${String(rest[1] ?? 'unknown')}`
  return `${String(type)} ${String(rest[0])}`
}

export const conditionText = (terms: Atom[][]) => terms.length ? terms.map(term => term.map(atomText).join(' and ')).join(', or ') : ''
