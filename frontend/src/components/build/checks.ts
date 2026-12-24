/** The guided part of a verification request: one check per form, compiled to the server's `NativeCheck`. */
import type { BuildObligation } from '../../api/build'

export type CheckKind = 'exit' | 'static' | 'stdout' | 'http' | 'persistence'
export type Probe = { method: string; path: string; body: string; status: string; expected: string }
export type CheckForm = {
  id: string; obligation: string; kind: CheckKind; recipe: string; target: string; seconds: string
  stdin: string; stdout: string; port: string; probes: Probe[]
}
export type PolicyForm = { id: string; kind: string; recipe: string; target: string }

/** Which observation can support which class of obligation. The server applies the same table. */
const BY_CLASS: Record<string, CheckKind[]> = {
  toolchain: ['exit'], static: ['static'], behavior: ['http', 'stdout', 'persistence'], security: ['http'],
  persistence: ['persistence'], contract: ['http', 'persistence'],
}
export const kindsFor = (item: BuildObligation | undefined): CheckKind[] => BY_CLASS[item?.property_class ?? ''] ?? ['http', 'stdout', 'persistence', 'static', 'exit']
export const KIND_LABELS: Record<CheckKind, string> = {
  http: 'A server answers a request', persistence: 'Data survives a restart', stdout: 'A program prints an exact result',
  static: 'The compiler accepts it', exit: 'A program exits successfully',
}
const RECIPES: Record<CheckKind, string[]> = {
  http: ['python_script', 'node_script'], persistence: ['python_script', 'node_script'], stdout: ['python_script', 'node_script'],
  static: ['python_syntax', 'typescript_strict'], exit: ['python_script', 'node_script', 'typescript', 'python_syntax', 'typescript_strict'],
}
export const recipesFor = (kind: CheckKind) => RECIPES[kind]
export const RECIPE_LABELS: Record<string, string> = {
  python_script: 'Python script', node_script: 'Node script', typescript: 'TypeScript project (tsconfig)', python_syntax: 'Python syntax', typescript_strict: 'Strict TypeScript file',
}

const probe = (): Probe => ({ method: 'GET', path: '/', body: '', status: '200', expected: '' })
export function newCheck(item: BuildObligation, id = crypto.randomUUID()): CheckForm {
  const kind = kindsFor(item)[0]
  return { id, obligation: item.id, kind, recipe: recipesFor(kind)[0], target: '', seconds: '60', stdin: '', stdout: '', port: '8000', probes: [probe(), probe()] }
}
/** Keeps what was typed and moves only to a recipe the new kind allows. */
export const withKind = (check: CheckForm, kind: CheckKind): CheckForm => ({ ...check, kind, recipe: recipesFor(kind).includes(check.recipe) ? check.recipe : recipesFor(kind)[0] })
export const probesOf = (check: CheckForm) => check.kind === 'http' ? check.probes.slice(0, 1) : check.kind === 'persistence' ? check.probes : []

export function compileCheck(check: CheckForm): Record<string, unknown> {
  const probes = probesOf(check)
  return {
    id: check.id, obligation: check.obligation, kind: check.kind,
    job: {
      recipe: check.recipe, target: check.target.trim(), seconds: Number(check.seconds),
      ...(check.kind === 'stdout' ? { stdin: check.stdin } : {}),
      ...(probes.length ? { probes: probes.map(item => ({ port: Number(check.port), path: item.path, method: item.method, body: item.body })) } : {}),
      ...(check.kind === 'persistence' ? { restart_between_probes: true } : {}),
    },
    ...(check.kind === 'stdout' ? { expected_stdout: check.stdout, application_interface: true } : {}),
    ...(probes.length ? { expected_responses: probes.map(item => ({ status: Number(item.status), body: item.expected })) } : {}),
  }
}
export const compilePolicy = (items: PolicyForm[]) => items.length ? { checks: items.map(item => ({ kind: item.kind, recipe: { recipe: item.recipe, target: item.target.trim() } })) } : null
export const lines = (text: string) => text.split('\n').map(item => item.trim()).filter(Boolean)
