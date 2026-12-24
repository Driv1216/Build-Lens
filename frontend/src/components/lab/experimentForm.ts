import type { ExperimentConfig, LabStatus, ParamSpec, PipelineCatalogEntry } from '../../api/lab'

export type FormState = { name: string; pipeline: string; mode: string; source: string; values: Record<string, string | boolean> }

const asText = (spec: ParamSpec, value: unknown): string | boolean =>
  spec.kind === 'bool' ? Boolean(value) : Array.isArray(value) ? value.join(', ') : String(value ?? '')

export function vectorChoices(mode: string): string[] {
  return mode === 'native_chunks' ? ['reuse-stored', 'reuse-or-compute', 'compute', 'deterministic-fake'] : ['compute', 'reuse-or-compute', 'deterministic-fake']
}

export function defaultsFor(pipeline: PipelineCatalogEntry): Pick<FormState, 'pipeline' | 'mode' | 'source' | 'values'> {
  const mode = pipeline.corpus_modes[0]
  return { pipeline: pipeline.id, mode, source: vectorChoices(mode)[0], values: Object.fromEntries(Object.entries(pipeline.params).map(([key, spec]) => [key, asText(spec, spec.default)])) }
}

export function initialForm(status: LabStatus, saved: ExperimentConfig | null): FormState | null {
  const pipeline = status.pipelines.find(item => item.id === saved?.pipeline) ?? status.pipelines.find(item => item.available) ?? status.pipelines[0]
  if (!pipeline) return null
  const defaults = defaultsFor(pipeline)
  if (!saved || saved.pipeline !== pipeline.id) return { name: 'my-experiment', ...defaults }
  return { name: saved.name, pipeline: pipeline.id, mode: saved.corpus?.mode ?? defaults.mode, source: saved.embedding?.source ?? defaults.source,
    values: { ...defaults.values, ...Object.fromEntries(Object.entries(saved.params ?? {}).flatMap(([key, value]) => pipeline.params[key] ? [[key, asText(pipeline.params[key], value)]] : [])) } }
}

function read(spec: ParamSpec, value: string | boolean): unknown {
  if (typeof value === 'boolean' || spec.kind === 'choice') return value
  const numbers = (spec.kind.endsWith('list') ? value.split(',') : [value]).map(item => item.trim() === '' ? NaN : Number(item))
  if (numbers.some(item => !Number.isFinite(item) || (spec.kind.startsWith('int') && !Number.isInteger(item))
    || (spec.minimum !== null && item < spec.minimum) || (spec.maximum !== null && item > spec.maximum))) return undefined
  return spec.kind.endsWith('list') ? numbers : numbers[0]
}

/** The configuration to send, and the settings whose value cannot be sent. */
export function toConfig(form: FormState, pipeline: PipelineCatalogEntry, saved: ExperimentConfig | null): { config: ExperimentConfig; problems: string[] } {
  const params = Object.fromEntries(Object.entries(pipeline.params).map(([key, spec]) => [key, read(spec, form.values[key] ?? '')]))
  // Filters have no field here. They are kept while the experiment still reads the same thing.
  const same = saved?.pipeline === form.pipeline && saved.corpus?.mode === form.mode
  return { config: { name: form.name, pipeline: form.pipeline, corpus: same ? saved.corpus : { mode: form.mode }, embedding: { source: form.source }, params },
    problems: Object.keys(params).filter(key => params[key] === undefined) }
}
