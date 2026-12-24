import { useEffect, useId, useRef, type ReactNode } from 'react'

/** A native modal dialog. Escape closes it and focus returns to the element that opened it. */
export function Dialog({ open, title, onClose, children, className }: {
  open: boolean; title: string; onClose: () => void; children: ReactNode; className?: string
}) {
  const id = useId()
  const element = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    if (!open) return
    const opener = document.activeElement
    const dialog = element.current
    if (dialog && !dialog.open) dialog.showModal()
    return () => {
      dialog?.close()
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus()
    }
  }, [open])
  if (!open) return null
  return <dialog ref={element} className={['dialog', className].filter(Boolean).join(' ')} aria-labelledby={id}
    onCancel={event => { event.preventDefault(); onClose() }}
    onMouseDown={event => { if (event.target === element.current) onClose() }}>
    <div className="dialog-body"><h2 id={id}>{title}</h2>{children}</div>
  </dialog>
}
