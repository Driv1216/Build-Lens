import type { ModelRoute } from '../../api/build'
import type { ApprovalRequest } from '../../ui'

/** The binding in an approved preview is the authority for the route, including its limits. */
export function routeScope(value: unknown): ApprovalRequest['scope'] {
  if (typeof value !== 'object' || !value) return []
  const route = value as ModelRoute
  const choice = route.reason?.startsWith('OPERATOR_PINNED') ? 'operator choice'
    : route.reason === 'CHEAPEST_QUALIFIED' ? 'cheapest' : 'selection reason unknown'
  return [
    { label: 'Route', value: [route.key ?? route.model, choice, route.qualification ?? 'qualification unknown',
      route.locality?.replaceAll('_', ' ') ?? 'locality unknown'].filter(Boolean).join(', ') },
    { label: 'Cost ceiling', value: route.ceiling_usd == null ? 'Unknown' : '$' + route.ceiling_usd },
  ]
}
