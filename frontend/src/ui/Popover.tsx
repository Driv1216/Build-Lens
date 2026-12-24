import { useEffect, useId, useRef, useState, type ReactNode } from 'react'

/** A button that discloses a panel. Escape, an outside press or leaving with Tab closes it. */
export function Popover({ label, name, children, align = 'start', className }: {
  label: ReactNode
  /** Accessible name when the visible label is not enough. It must contain the visible text. */
  name?: string
  children: (close: () => void) => ReactNode; align?: 'start' | 'end'; className?: string
}) {
  const [open, setOpen] = useState(false)
  const id = useId()
  const root = useRef<HTMLDivElement>(null)
  const button = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    if (!open) return
    const outside = (event: Event) => { if (!root.current?.contains(event.target as Node)) setOpen(false) }
    document.addEventListener('pointerdown', outside)
    document.addEventListener('focusin', outside)
    return () => { document.removeEventListener('pointerdown', outside); document.removeEventListener('focusin', outside) }
  }, [open])
  const close = () => { setOpen(false); button.current?.focus() }
  return <div ref={root} className={['popover', align === 'end' ? 'popover-end' : '', className].filter(Boolean).join(' ')}
    onKeyDown={event => { if (event.key === 'Escape' && open) { event.stopPropagation(); close() } }}>
    <button ref={button} type="button" className="popover-button" aria-expanded={open} aria-controls={open ? id : undefined}
      aria-label={name} onClick={() => setOpen(value => !value)}>{label}</button>
    {open ? <div className="popover-panel" id={id}><Content render={children} close={close} /></div> : null}
  </div>
}

function Content({ render, close }: { render: (close: () => void) => ReactNode; close: () => void }) {
  return render(close)
}
