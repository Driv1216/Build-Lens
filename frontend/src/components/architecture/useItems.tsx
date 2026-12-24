import type { ReactNode } from 'react'
import { Cite } from '../evidence/Cite'
import { useExhibit } from '../evidence/useExhibit'
import { ItemExhibit } from './ItemExhibit'
import type { Item } from './words'

/** Numbers the items of a view in reading order and shows the open one beside the page. */
export function useItems(items: Item[], revision: string, reasons: readonly string[]): { cite: (item: Item) => ReactNode; exhibit: ReactNode } {
  const { open, show, close } = useExhibit()
  const numbers = new Map<string, number>()
  for (const item of items) if (!numbers.has(item.id)) numbers.set(item.id, numbers.size + 1)
  const selected = items.find(item => item.id === open)
  return {
    cite: item => <Cite number={numbers.get(item.id)!} target={{ locator: item.module?.replace(/^module:/, '') ?? 'the architecture model', start: item.line }} open={open === item.id} onOpen={() => show(item.id)} />,
    exhibit: selected ? <ItemExhibit key={selected.id} item={selected} number={numbers.get(selected.id)!} revision={revision} reasons={reasons} onClose={close} /> : null,
  }
}
