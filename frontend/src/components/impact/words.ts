import type { ImpactChange, ImpactFinding } from '../../api/impact'

const CONSEQUENCES: Record<string, string> = {
  potential_exposure: 'Could be affected',
  baseline_relationship_exposure: 'Was connected to the code before the change',
  missing_required_argument: 'Calls it without the argument that is now required',
  too_many_positional_arguments: 'Passes more arguments than it now accepts',
  duplicate_argument: 'Passes an argument twice',
  unexpected_keyword: 'Passes a named argument it no longer accepts',
  call_target_declaration_removed: 'Calls something that is no longer declared in the file',
  matched_field_consumer: 'Reads the changed field',
  matched_cross_file_field_consumer: 'Reads the changed field from another file',
  matched_column_read: 'Reads the changed column',
  matched_column_write_input: 'Writes the changed column',
  mapped_column_read: 'Reads the changed column',
  conditional_operation_changed: 'Runs under a condition that changed',
  conditional_source_default_changed: 'Uses the changed default when nothing else is set',
  environment_lookup_key_changed: 'Reads a different environment setting',
  declared_session_operation_order_changed: 'Uses the database session in a different order',
  rule_violation_observed_on_one_side: 'Breaks an architecture rule on one side only',
  new_response_declaration_omits_old_field: 'May rely on a response field that is gone',
  old_consumer_exposed_to_route_shape_change: 'Still sends the old request',
  old_request_contract_allows_omitting_new_required_query: 'May not send the query field that is now required',
  old_request_contract_allows_omitting_new_required_body_field: 'May not send the body field that is now required',
  test_literal_input_in_changed_region: 'Tests an input whose result changes',
  test_asserts_affected_response_field: 'Checks the changed response field',
  test_supplies_body_without_new_required_field: 'Sends a body without the field that is now required',
  test_client_execution_exposure: 'Calls the changed endpoint',
}

const PROPERTIES: Record<string, string> = {
  signature: 'parameters', return_field: 'returned field', integer_guard: 'number in a condition', declaration: 'declaration',
  declaration_syntax: 'code', artifact_bytes: 'file contents', environment_default: 'environment default', environment_key: 'environment setting',
  framework_version_declaration: 'framework version', orm_column_declaration: 'table column', api_route_declaration: 'route',
  api_query_contract: 'query field', api_body_contract: 'request body field', api_response_contract: 'response field',
  architecture_rule_observation: 'architecture rule', exposure: 'connected code',
}

const COMPARISONS: Record<string, string> = {
  one_sided_observation: 'seen on one side only', introduced: 'added', removed: 'removed', modified: 'changed',
  unavailable: 'could not be compared', incomparable: 'cannot be compared',
}

const MECHANISMS: Record<string, string> = {
  compatibility: 'The way it is called', control: 'A condition', data: 'A value', shared_state: 'Shared data', architecture: 'An architecture rule',
  configuration: 'Configuration', reference: 'A mention by name, not a call', structural: 'The structure of the code',
}

const plain = (value: string) => value.replaceAll('_', ' ')
const first = (value: string) => value.charAt(0).toUpperCase() + value.slice(1)

export const consequenceText = (value: string) => CONSEQUENCES[value] ?? first(plain(value))
export const propertyText = (value: string) => PROPERTIES[value] ?? plain(value)
export function comparisonText(change: Pick<ImpactChange, 'comparison' | 'before' | 'after'>): string {
  if (change.comparison) return COMPARISONS[change.comparison] ?? plain(change.comparison)
  return change.before == null ? 'added' : change.after == null ? 'removed' : 'changed'
}
export const mechanismText = (value: string) => MECHANISMS[value] ?? first(plain(value))

/** The order of the report: what is most likely to break comes first. */
export const PRIORITIES: { id: string; title: string; note: string }[] = [
  { id: 'review_first', title: 'Look at these first', note: 'A call or a condition stops fitting, if the change is made as described.' },
  { id: 'review', title: 'Then these', note: 'They use a value that changes.' },
  { id: 'inspect', title: 'Connected code', note: 'The code leads here. Nothing shows that it breaks.' },
]
export const priorityOf = (finding: ImpactFinding) => PRIORITIES.some(item => item.id === finding.priority?.level) ? finding.priority!.level : 'inspect'

export function subjectName(finding: Pick<ImpactFinding, 'entity' | 'label'>): string {
  return finding.label || finding.entity
}
