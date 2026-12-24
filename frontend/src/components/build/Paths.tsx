/** Repository paths, one per line. */
export function Paths({ items, folder = false }: { items: string[]; folder?: boolean }) {
  return items.length ? <ul className="plain-list paths">{items.map(item => <li key={item}><code>{item}{folder && !item.endsWith('/') ? '/' : ''}</code></li>)}</ul> : <span className="muted">None</span>
}
