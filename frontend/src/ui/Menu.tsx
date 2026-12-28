import { Fragment, useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from 'react'
import { Icon, type IconName } from '../shell/icons'

export type Choice = { id: string; label: string; hint?: string; icon?: IconName; group?: string }

/** A button with a menu. Arrow keys move, Enter chooses, Escape closes and gives the focus back. */
export function Menu({ label, choices, value, onChoose, children, side = 'below', align = 'left', className = 'btn-quiet' }: {
  /** The accessible name. It must contain the visible text. */
  label: string
  choices: Choice[]; value?: string; onChoose: (id: string) => void; children: ReactNode
  side?: 'above' | 'below'; align?: 'left' | 'right'; className?: string
}) {
  const [open, setOpen] = useState(false)
  const root = useRef<HTMLDivElement>(null)
  const button = useRef<HTMLButtonElement>(null)
  const id = useId()
  const items = () => [...root.current?.querySelectorAll<HTMLElement>('.menu-item') ?? []]
  useEffect(() => {
    if (!open) return
    const first = root.current?.querySelector<HTMLElement>('[aria-checked=true]') ?? root.current?.querySelector<HTMLElement>('.menu-item')
    first?.focus()
    const outside = (event: Event) => { if (!root.current?.contains(event.target as Node)) setOpen(false) }
    document.addEventListener('pointerdown', outside)
    return () => document.removeEventListener('pointerdown', outside)
  }, [open])
  const close = () => { setOpen(false); button.current?.focus() }
  function onKeyDown(event: KeyboardEvent) {
    if (!open) return
    const all = items()
    const at = all.indexOf(document.activeElement as HTMLElement)
    const next = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: all.length - 1 }[event.key]
    if (next !== undefined) { event.preventDefault(); all[(next + all.length) % all.length]?.focus() }
    if (event.key === 'Escape') { event.stopPropagation(); close() }
    if (event.key === 'Tab') setOpen(false)
  }
  return <div className="menu-root" ref={root} onKeyDown={onKeyDown}>
    <button ref={button} type="button" className={className} aria-haspopup="menu" aria-expanded={open} aria-controls={open ? id : undefined} aria-label={label} onClick={() => setOpen(value => !value)}>{children}</button>
    {open ? <div id={id} role="menu" aria-label={label} className={`menu-list menu-${side} menu-${align}`}>{choices.map((item, index) => <Fragment key={item.id}>
      {item.group && item.group !== choices[index - 1]?.group ? <h3 role="presentation">{item.group}</h3> : null}
      <button type="button" tabIndex={-1} className="menu-item" role={value === undefined ? 'menuitem' : 'menuitemradio'} aria-checked={value === undefined ? undefined : item.id === value}
        onClick={() => { close(); onChoose(item.id) }}>
        {item.icon ? <Icon name={item.icon} /> : null}<span><span>{item.label}</span>{item.hint ? <small>{item.hint}</small> : null}</span>{item.id === value ? <Icon name="check" /> : null}</button>
    </Fragment>)}</div> : null}
  </div>
}
