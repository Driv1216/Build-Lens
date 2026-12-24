import type { Investigation, Question } from '../../api/investigations'
import type { Tone } from '../../ui'

export const STATUS: Record<Investigation['status'], { tone: Tone; text: string; reason: string }> = {
  running: { tone: 'none', text: 'Looking', reason: 'It reads the snapshot step by step. You can leave this page, and it waits for you.' },
  paused: { tone: 'warn', text: 'Paused', reason: 'Nothing runs until you resume it.' },
  awaiting_approval: { tone: 'warn', text: 'Waiting for your approval', reason: 'A request to a model is ready. Nothing has been sent.' },
  completed: { tone: 'ok', text: 'Finished', reason: 'Every step it could take is done.' },
  cancelled: { tone: 'warn', text: 'Cancelled', reason: 'It was stopped. What it found until then is kept.' },
  stale: { tone: 'warn', text: 'Out of date', reason: 'The code was analysed again while it was looking. Start it again to use the new analysis.' },
}
export const ENDED: readonly string[] = ['completed', 'cancelled', 'stale']

const STOPPED: Record<string, string> = {
  work_limit: 'It reached its limits before every step was done.', context_limited: 'There was more evidence than it can hold.',
  coverage_boundary: 'It followed everything it could reach.',
}
export const stopText = (reason: string) => STOPPED[reason] ?? `It stopped: ${reason.replaceAll('_', ' ')}.`

export const DISPOSITION: Record<Question['disposition'], { tone: Tone; text: string }> = {
  open: { tone: 'none', text: 'Open' }, resolved: { tone: 'ok', text: 'Evidence found' }, bounded: { tone: 'warn', text: 'Partly covered' }, unresolved: { tone: 'warn', text: 'No answer' },
}
export const STANDING: Record<string, { tone: Tone; text: string }> = {
  supported_conditional: { tone: 'none', text: 'Supported, under conditions' }, unresolved: { tone: 'warn', text: 'Not decided' }, contradicted: { tone: 'fail', text: 'Contradicted' },
}
export const AUTHOR: Record<string, string> = { native_agenda: 'Worked out by fixed rules', operator: 'Written by a person' }
export const TOOLS: Record<string, string> = {
  list_files: 'List of files', read_file: 'File', search_text: 'Text search', search_symbols: 'Name search', retrieve_knowledge: 'Search', inspect_entity: 'Entity',
  query_architecture: 'Architecture', trace_flow: 'Flow', analyze_impact: 'Impact', runtime_episode: 'Recorded run',
}

export const PROFILES = [
  { id: 'local', label: 'Local, no model', text: 'Up to 12 steps and 75 seconds of work.' },
  { id: 'standard', label: 'Standard', text: 'Up to 18 steps, 3 requests to a model and 2 minutes of work.' },
  { id: 'deeper', label: 'Deeper', text: 'Up to 36 steps, 5 requests to a model and 4 minutes of work.' },
] as const
