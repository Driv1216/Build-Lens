import type { Entity } from '../../api/semantic'
import { words } from '../evidence/format'

export function kindWord(item: Pick<Entity, 'kind' | 'symbol_kind'>): string {
  if (item.kind === 'symbol') return item.symbol_kind ? words(item.symbol_kind) : 'symbol'
  return { file: 'file', component: 'component', hook: 'hook', api_endpoint: 'API endpoint', db_table: 'database table' }[item.kind]
}
