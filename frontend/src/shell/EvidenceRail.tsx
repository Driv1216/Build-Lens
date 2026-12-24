import { useEffect, useRef, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { useShell } from './context'
import { Icon } from './icons'

/**
 * One exhibit beside the page: a column from 1200 px, a drawer below. Render it while something is
 * selected and unmount it to close. Focus moves to its heading and returns on close.
 * Change `exhibit` with the selection so the heading takes focus again.
 */
export function EvidenceRail({ title, exhibit, onClose, children }: { title: string; exhibit: string; onClose: () => void; children: ReactNode }) {
  const shell = useShell()
  const heading = useRef<HTMLHeadingElement>(null)
  const setOpen = shell?.setRailOpen
  useEffect(() => {
    const opener = document.activeElement
    setOpen?.(true)
    return () => {
      setOpen?.(false)
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus()
    }
  }, [setOpen])
  const target = shell?.rail
  useEffect(() => { heading.current?.focus() }, [exhibit, target])
  if (!target) return null
  return createPortal(<div className="rail-body" onKeyDown={event => { if (event.key === 'Escape') onClose() }}>
    <div className="rail-head"><h2 ref={heading} tabIndex={-1}>{title}</h2>
      <button type="button" className="btn-quiet icon-button" aria-label="Close evidence" onClick={onClose}><Icon name="close" /></button></div>
    {children}
  </div>, target)
}
