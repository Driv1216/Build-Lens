import type { ArchDiagnostic, ArchEdge, ArchNode, ClassSet, EvidenceLink, Tier } from '../../api/architecture'
import { words } from '../evidence/format'
import { visible } from '../evidence/visible'

export function label(key: string): string {
  if (key === 'workspace:.') return 'Repository root'
  return visible(key.replace(/^(module|container|workspace|external|db_table|endpoint):(symbol:)?/, ''))
}
export const shortLabel = (key: string) => label(key).split('/').pop() ?? label(key)

const KINDS: Record<string, string> = {
  module: 'file', container: 'folder', workspace: 'workspace', external_package: 'package', external_destination: 'external host',
  api_endpoint: 'endpoint', client_call: 'request', db_table: 'database table', frontend_route: 'browser route', router: 'router', functional_slice: 'feature group', layer_candidate: 'layer order',
}
export const kindWord = (node: Pick<ArchNode, 'kind' | 'attributes'>) => node.kind === 'container' && node.attributes.python_package ? 'package' : KINDS[node.kind] ?? words(node.kind)

/** Why a node's outgoing imports may be incomplete. States that are complete have no entry. */
export const COVERAGE: Record<string, { short: string; text: string }> = {
  partial: { short: 'partly read', text: 'Only part of this file was read, so some of its imports may be missing.' },
  not_current: { short: 'read by an older version', text: 'This file was read by an older extractor, so its imports are not used.' },
  structure_failed: { short: 'could not be parsed', text: 'This file could not be parsed, so its imports are unknown.' },
  not_analysed: { short: 'not analysed', text: 'This file was not analysed, so its imports are unknown.' },
}

const CLASSES: Record<string, string> = {
  unconditional: 'always runs', presumed_unconditional: 'probably always runs', conditional: 'runs under a condition',
  elision_dependent: 'may be removed at build time', type_level: 'types only', deferred: 'runs later, inside a function',
}
export const classWord = (value: string | null) => value ? CLASSES[value] ?? words(value) : null
export const CLASS_SETS: { value: ClassSet; text: string }[] = [
  { value: 'S0', text: 'That always run' }, { value: 'S1', text: 'That probably always run' }, { value: 'S2', text: 'Also conditional ones' },
  { value: 'S3', text: 'Also types only' }, { value: 'S4', text: 'All, also deferred ones' },
]
const COUNTED: Record<ClassSet, string> = {
  S0: 'counting imports that always run', S1: 'counting imports that always or probably run', S2: 'counting conditional imports too', S3: 'counting conditional and type-only imports too', S4: 'counting every import',
}
export const classSetText = (value: ClassSet) => COUNTED[value]

const VERBS: Record<string, string> = {
  imports: 'imports', reexports: 'passes on exports from', depends_on: 'depends on', defines_router: 'defines the router', mounts_router: 'mounts', defines_endpoint: 'defines',
  issues_request: 'sends', calls_endpoint: 'may call', targets_destination: 'sends to', maps_table: 'maps', migrates_table: 'creates', references_table: 'refers to', uses_model: 'uses the model of',
  declares_dependency: 'declares', routes_to: 'shows', member_of: 'belongs to',
}
export const verb = (kind: string) => VERBS[kind] ?? words(kind)

export const RESOLUTION: Record<string, string> = {
  resolved: 'Resolved to a file here', external: 'Outside this repository', ambiguous: 'Several files fit', unresolved: 'Not resolved', not_found: 'Not found', not_attempted: 'Not attempted',
}

/** Something with recorded evidence that can be opened as an exhibit. */
export type Item = {
  id: string; tier: Tier; statement: string; evidence: EvidenceLink[]
  /** The file whose stored source holds the evidence. */
  module?: string; line?: number; gaps: string[]
}

export function edgeItem(edge: ArchEdge): Item {
  const unresolved = edge.target_key === null
  const status = edge.resolution_status
  return {
    id: `edge:${edge.key}`, tier: edge.tier, evidence: edge.evidence, line: typeof edge.attributes.line === 'number' ? edge.attributes.line : undefined,
    statement: `${label(edge.source_key)} ${verb(edge.kind)} ${edge.target_key ? label(edge.target_key) : visible(edge.target_text ?? 'something unknown')}`,
    module: edge.source_key.startsWith('module:') ? edge.source_key : undefined,
    gaps: [...edge.conditions, ...(unresolved && status && status !== 'external' && !edge.conditions.length ? [`${RESOLUTION[status] ?? words(status)}.`] : [])],
  }
}

export function findingItem(item: ArchDiagnostic): Item {
  const list = (key: string) => Array.isArray(item.attributes[key]) ? item.attributes[key] as string[] : []
  return {
    id: `finding:${item.ordinal}`, tier: item.tier, evidence: item.evidence,
    statement: item.code === 'ABSENCE_NOT_DETERMINABLE' ? `Cannot be determined: ${findingTitle(String(item.attributes.claim ?? 'absence')).toLowerCase()}` : findingTitle(item.code),
    module: item.subjects.find(key => key.startsWith('module:')), gaps: [...list('conditions'), ...list('blocking_gaps'), ...list('limitations')],
  }
}

const FINDINGS: Record<string, string> = {
  IMPORT_CYCLE: 'Files import each other in a circle', AGGREGATE_DEPENDENCY_CYCLE: 'Folders depend on each other in a circle',
  ALIAS_NOT_RESOLVED: 'An import alias is not explained', IMPORT_NOT_FOUND: 'An import matches no file', IMPORT_AMBIGUOUS: 'An import fits several files',
  FILE_NOT_ANALYSED: 'A file was not analysed', PARTIAL_PARSE: 'A file was only partly read', IMPORTS_NOT_EXTRACTED: 'Imports are not read for this language',
  DYNAMIC_IMPORT_OPAQUE: 'An import is computed at run time', OPAQUE_DYNAMIC_IMPORT: 'An import is computed at run time', STAR_IMPORT: 'A star import hides which names are used', SELF_IMPORT: 'A file imports itself',
  PRODUCTION_IMPORTS_TEST: 'Production code imports a test', RUNTIME_IMPORTS_MIGRATION: 'Runtime code imports a migration', CROSS_WORKSPACE_RELATIVE_IMPORT: 'A relative import leaves its workspace',
  DECLARED_NOT_OBSERVED_IMPORTED: 'A declared package is never imported', IMPORTED_NOT_DECLARED: 'An imported package is not declared', DECLARED_NOT_MATCHED_BY_IMPORT_NAME: 'A declared package has no import with its name',
  NO_OBSERVED_MIGRATION: 'No migration creates this table', NO_OBSERVED_MODEL: 'No model describes this table', CLIENT_CALL_NO_CANDIDATE: 'A request matches no endpoint', CLIENT_CALL_AMBIGUOUS: 'A request fits several endpoints',
  DUPLICATE_ROUTE: 'A route is declared twice', LAYER_CANDIDATE_INVERSION: 'A dependency runs against the usual direction', DECLARATION_CONTRACT_NOT_CURRENT: 'A file was read by an older version',
  METHOD_MISMATCH_NEAR_MATCH: 'A request path matches with another method', ROUTER_NOT_MOUNTED: 'A router is not mounted', UNRECOGNIZED_CLIENT: 'A request uses an unknown client',
}
export function findingTitle(code: string): string {
  const text = FINDINGS[code] ?? words(code).toLowerCase()
  return text.charAt(0).toUpperCase() + text.slice(1)
}

export const METRICS: Record<string, string> = {
  fan_in: 'Imported by', fan_out: 'Imports', external_packages: 'Packages used', unresolved_names: 'Unresolved names', importing_modules: 'Imported by',
  efferent_modules: 'Uses files outside', afferent_modules: 'Used by files outside', instability: 'Instability',
}
