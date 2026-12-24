import type { ExhibitTarget } from '../../ui'
import { lineRange } from './format'

/**
 * A numbered citation that opens its exhibit. The accessible name starts with the visible text, so
 * a person using speech can say what they see.
 */
export function Cite({ number, target, open = false, onOpen }: { number: number; target: ExhibitTarget; open?: boolean; onOpen: () => void }) {
  const lines = lineRange(target.start, target.end)
  return <button type="button" className="exhibit" aria-pressed={open} onClick={onOpen}
    aria-label={`E${number}, exhibit from ${target.locator}${lines ? ` ${lines}` : ''}`}>E{number}</button>
}
