import type { ImpactOperation } from '../../api/impact'

export type OperationKind = ImpactOperation['kind']
export const OPERATIONS: { id: OperationKind; label: string; target: string; member?: string }[] = [
  { id: 'require_parameter', label: 'Require a parameter', target: 'Function', member: 'Parameter' },
  { id: 'remove_parameter', label: 'Remove a parameter', target: 'Function', member: 'Parameter' },
  { id: 'remove_return_field', label: 'Remove a returned field', target: 'Function', member: 'Field' },
  { id: 'set_return_boolean', label: 'Change a returned true or false', target: 'Function', member: 'Field' },
  { id: 'set_integer_threshold', label: 'Change a number in a condition', target: 'Function' },
  { id: 'rename_symbol', label: 'Rename a function', target: 'Function' },
  { id: 'remove_symbol', label: 'Remove a function', target: 'Function' },
  { id: 'remove_api_field', label: 'Remove an API field', target: 'Endpoint function', member: 'Field' },
  { id: 'require_api_field', label: 'Require an API field', target: 'Endpoint function', member: 'Field' },
  { id: 'rename_api_field', label: 'Rename an API field', target: 'Endpoint function', member: 'Field' },
  { id: 'set_endpoint_path', label: 'Change an endpoint path', target: 'Endpoint function' },
  { id: 'set_endpoint_method', label: 'Change an endpoint method', target: 'Endpoint function' },
  { id: 'remove_database_column', label: 'Remove a table column', target: 'Model class', member: 'Column' },
  { id: 'set_database_constraint', label: 'Change a column constraint', target: 'Model class', member: 'Column' },
  { id: 'set_configuration_default', label: 'Change an environment default', target: 'Function or module', member: 'Environment variable' },
]

/** The fields as typed. Only the ones the chosen kind uses are sent. */
export type OperationFields = {
  kind: OperationKind; target: string; member: string; newName: string; value: string
  valueType: 'string' | 'integer' | 'boolean' | 'null'
  family: 'query' | 'body' | 'response'; constraint: 'nullable' | 'unique' | 'primary_key'
}
export const EMPTY_OPERATION: OperationFields = {
  kind: 'require_parameter', target: '', member: '', newName: '', value: '', valueType: 'string', family: 'response', constraint: 'nullable',
}

export const spec = (kind: OperationKind) => OPERATIONS.find(item => item.id === kind)!
export const isApiField = (kind: OperationKind) => kind === 'remove_api_field' || kind === 'require_api_field' || kind === 'rename_api_field'
export const isRename = (kind: OperationKind) => kind === 'rename_symbol' || kind === 'rename_api_field'
export const isBoolean = (kind: OperationKind) => kind === 'set_return_boolean' || kind === 'set_database_constraint'

function operationValue({ kind, value, valueType }: OperationFields): ImpactOperation['value'] {
  if (isBoolean(kind)) return value === 'true'
  if (kind === 'set_integer_threshold') return Number(value)
  if (kind === 'set_endpoint_path' || kind === 'set_endpoint_method') return value
  if (kind !== 'set_configuration_default' || valueType === 'null') return null
  return valueType === 'boolean' ? value === 'true' : valueType === 'integer' ? Number(value) : value
}

export function toOperation(fields: OperationFields): ImpactOperation {
  const { kind } = fields
  return {
    kind, target: fields.target.trim(), member: spec(kind).member ? fields.member.trim() : '',
    ...(isRename(kind) ? { new_name: fields.newName.trim() } : {}),
    ...(isApiField(kind) ? { family: fields.family } : {}),
    ...(kind === 'set_database_constraint' ? { constraint: fields.constraint } : {}),
    value: operationValue(fields),
  }
}

/** One line a person can check before the analysis runs. */
export function operationText(operation: ImpactOperation): string {
  const label = OPERATIONS.find(item => item.id === operation.kind)?.label ?? operation.kind.replaceAll('_', ' ')
  const value = operation.value === null || operation.value === undefined ? '' : ` = ${String(operation.value)}`
  return `${label}: ${[operation.target, operation.member].filter(Boolean).join('.')}${value}${operation.new_name ? ` → ${operation.new_name}` : ''}`
}
