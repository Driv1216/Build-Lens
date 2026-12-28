import { Suspense, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useLocation, useNavigationType } from 'react-router'
import { JobsTray } from '../jobs/JobsTray'
import { useProject } from '../project/context'
import { useLedger } from '../project/stages'
import { Button, Loading } from '../ui'
import { onAnnounce } from '../ui/announce'
import { CommandPalette } from './CommandPalette'
import { ShellContext, type ShellValue } from './context'
import { ErrorBoundary } from './ErrorBoundary'
import { Icon } from './icons'
import { SnapshotMenu } from './ScopeBar'
import { ExpiryWarning, SessionChip } from './SessionChip'
import { Sidebar } from './Sidebar'
import { MAC } from './platform'

const narrow = () => window.matchMedia?.('(max-width: 820px)').matches ?? false

/** The frame around every project page: tasks and tools on the left, one page, and the evidence beside it. */
export function Shell({ children }: { children: ReactNode }) {
  const [palette, setPalette] = useState(false)
  // On a wide window the sidebar is a preference; on a narrow one it is a drawer that starts closed.
  const [side, setSide] = useState(() => !narrow())
  const toggle = useRef<HTMLButtonElement>(null)
  const { projectId, newer, choose } = useProject()
  const { pathname } = useLocation()
  const ledger = useLedger(projectId)
  const [shownPath, setShownPath] = useState(pathname)
  if (shownPath !== pathname) { setShownPath(pathname); if (narrow()) setSide(false) }

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (!(MAC ? event.metaKey : event.ctrlKey) || event.altKey || event.shiftKey) return
      const key = event.key.toLowerCase()
      if (key === 'k') { event.preventDefault(); setPalette(value => !value) }
      if (key === 'b') { event.preventDefault(); setSide(value => !value) }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  return <Frame side={side ? <Sidebar onHide={() => { setSide(false); window.setTimeout(() => toggle.current?.focus()) }} onSearch={() => setPalette(true)} /> : null}
    start={side ? null : <button ref={toggle} type="button" className="icon-button" aria-label="Show the sidebar" onClick={() => setSide(true)}><Icon name="sidebar" /></button>}
    end={<><SnapshotMenu />{ledger.data?.jobs_enabled ? <JobsTray key={projectId} project={projectId} /> : null}<SessionChip /></>}
    notices={<>
      <ExpiryWarning />
      {newer ? <div className="shell-notice" role="status"><p>Snapshot #{newer.sequence} is available. This page still shows the earlier one.</p>
        <Button onClick={() => choose(null)}>Show snapshot #{newer.sequence}</Button></div> : null}
    </>}>
    {children}
    <CommandPalette open={palette} onClose={() => setPalette(false)} />
  </Frame>
}

/** Skip link, live region, focus after navigation, and one error boundary per address. */
export function Frame({ side, start, end, notices, children }: { side?: ReactNode; start?: ReactNode; end?: ReactNode; notices?: ReactNode; children: ReactNode }) {
  const { pathname } = useLocation()
  const type = useNavigationType()
  const [head, setHead] = useState<HTMLElement | null>(null)
  const [rail, setRail] = useState<HTMLElement | null>(null)
  const [railOpen, setRailOpen] = useState(false)
  const [message, setMessage] = useState('')
  const focused = useRef(pathname)
  useEffect(() => { if (type === 'PUSH') window.scrollTo?.(0, 0) }, [pathname, type])
  useEffect(() => onAnnounce(text => { setMessage(''); window.setTimeout(() => setMessage(text), 50) }), [])
  const takeFocusRequest = useCallback((path: string) => {
    const moved = focused.current !== path
    focused.current = path
    return moved
  }, [])
  const value = useMemo<ShellValue>(() => ({ head, rail, setRailOpen, takeFocusRequest }), [head, rail, takeFocusRequest])
  return <ShellContext value={value}>
    <a className="skip-link" href="#content" onClick={event => { event.preventDefault(); document.getElementById('content')?.focus() }}>Skip to content</a>
    <div className={['shell-frame', side ? 'has-side' : '', railOpen ? 'rail-open' : ''].filter(Boolean).join(' ')}>
      {side}
      <div className="workspace">
        <header className="topbar">{start}<div ref={setHead} className="topbar-title" /><div className="topbar-tools">{end}</div></header>
        <main id="content" tabIndex={-1} className="sheet">
          {notices}
          <ErrorBoundary key={pathname}><Suspense fallback={<div className="page"><Loading>Opening the page…</Loading></div>}>{children}</Suspense></ErrorBoundary>
        </main>
      </div>
      <aside ref={setRail} className="rail" aria-label="Evidence" hidden={!railOpen} />
    </div>
    <p className="visually-hidden" role="status" aria-live="polite">{message}</p>
  </ShellContext>
}
