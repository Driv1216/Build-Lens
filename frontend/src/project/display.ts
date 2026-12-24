import type { ImportReference } from '../api/structure'

/** Repository paths can contain control and bidirectional characters that would alter the page. */
export function shownPath(value: string): string {
  return Array.from(value, character => {
    const code = character.codePointAt(0) ?? 0
    const control = code < 32 || (code >= 127 && code < 160)
    const bidi = (code >= 0x202a && code <= 0x202e) || (code >= 0x2066 && code <= 0x2069) || code === 0x200e || code === 0x200f
    return control || bidi ? '�' : character
  }).join('')
}

export const words = (value: string) => value.replaceAll('_', ' ')

export function countList(values: Record<string, number>): string {
  return Object.entries(values).map(([name, count]) => `${words(name)} ${count.toLocaleString()}`).join(', ') || 'none'
}

export function importText(item: ImportReference): string {
  const alias = item.alias ? ` as ${item.alias}` : ''
  if (item.form === 'from') return `from ${'.'.repeat(item.level)}${item.from_module ?? ''} import ${item.name}${alias}`
  if (item.form === 'import') return `import ${item.name}${alias}`
  const binding = item.name === '' ? '(side effect)' : item.name === '*' ? `* as ${item.alias ?? 'unnamed'}` : `${item.name}${alias}`
  return `${words(item.form)} ${binding} from '${item.from_module ?? ''}'`
}
