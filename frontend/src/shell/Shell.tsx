import { Suspense, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Link, NavLink, useLocation, useNavigationType } from 'react-router'
import { JobsTray } from '../jobs/JobsTray'
import { useProject } from '../project/context'
import { useLedger } from '../project/stages'
import { GROUPS, pageHref } from '../routes'
import { Button, Loading } from '../ui'
import { onAnnounce } from '../ui/announce'
import { CommandPalette } from './CommandPalette'
import { ShellContext, type ShellValue } from './context'
import { ErrorBoundary } from './ErrorBoundary'
import { Icon } from './icons'
import { ScopeBar } from './ScopeBar'
import { ExpiryWarning, SessionChip } from './SessionChip'
import { ThemeMenu } from './ThemeMenu'

const MAC = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform)

/** The frame around every project page: scope, navigation, one sheet, and the evidence rail. */
export function Shell({ children }: { children: ReactNode }) {
  const [palette, setPalette] = useState(false)
  const [nav, setNav] = useState(false)
  const menu = useRef<HTMLButtonElement>(null)
  const { projectId, newer, choose } = useProject()
  const { pathname } = useLocation()
  const ledger = useLedger(projectId)
  const [shownPath, setShownPath] = useState(pathname)
  if (shownPath !== pathname) { setShownPath(pathname); setNav(false) }

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key.toLowerCase() === 'k' && (MAC ? event.metaKey : event.ctrlKey) && !event.altKey && !event.shiftKey) {
        event.preventDefault()
        setPalette(value => !value)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  return <Frame className={nav ? 'nav-open' : ''} top={<>
    <button ref={menu} type="button" className="icon-button nav-toggle" aria-expanded={nav} aria-controls="navigation" aria-label="Navigation" onClick={() => setNav(value => !value)}><Icon name={nav ? 'close' : 'menu'} /></button>
    <Link to="/" className="brand">BuildLens</Link>
    <ScopeBar />
    <div className="tools">
      <button type="button" className="search-button" aria-keyshortcuts={MAC ? 'Meta+K' : 'Control+K'} onClick={() => setPalette(true)}>
        <Icon name="search" /><span className="search-text">Go to</span><kbd aria-hidden="true">{MAC ? '⌘K' : 'Ctrl K'}</kbd></button>
      {ledger.data?.jobs_enabled ? <JobsTray key={projectId} project={projectId} /> : null}
      <SessionChip />
    </div>
  </>} side={<nav id="navigation" className="nav" aria-label="Project pages" onKeyDown={event => {
    if (event.key === 'Escape' && nav) { setNav(false); menu.current?.focus() }
  }}><Navigation /></nav>} notices={<>
    <ExpiryWarning />
    {newer ? <div className="shell-notice" role="status"><p>Snapshot #{newer.sequence} is available. This page still shows the earlier one.</p>
      <Button onClick={() => choose(null)}>Show snapshot #{newer.sequence}</Button></div> : null}
  </>}>
    {children}
    <CommandPalette open={palette} onClose={() => setPalette(false)} />
  </Frame>
}

function Navigation() {
  const { projectId, pinned, snapshotId } = useProject()
  return <>{GROUPS.map(group => <section key={group.label} aria-labelledby={`nav-${group.label}`}>
    <h2 id={`nav-${group.label}`}>{group.label}</h2>
    <ul>{group.pages.map(page => <li key={page.id}><NavLink end={page.id === 'home'} to={pageHref(projectId, page.id, { snapshot: pinned ? snapshotId : undefined })}>{page.label}</NavLink></li>)}</ul>
  </section>)}
    <ThemeMenu /></>
}

/** Skip link, live region, focus after navigation, and one error boundary per address. */
export function Frame({ top, side, notices, children, className = '' }: { top: ReactNode; side?: ReactNode; notices?: ReactNode; children: ReactNode; className?: string }) {
  const { pathname } = useLocation()
  const type = useNavigationType()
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
  const value = useMemo<ShellValue>(() => ({ rail, setRailOpen, takeFocusRequest }), [rail, takeFocusRequest])
  return <ShellContext value={value}>
    <a className="skip-link" href="#content" onClick={event => { event.preventDefault(); document.getElementById('content')?.focus() }}>Skip to content</a>
    <div className={['shell-frame', side ? 'has-nav' : '', railOpen ? 'rail-open' : '', className].filter(Boolean).join(' ')}>
      <header className="topbar">{top}</header>
      {side}
      <main id="content" tabIndex={-1} className="sheet">
        {notices}
        <ErrorBoundary key={pathname}><Suspense fallback={<div className="page"><Loading>Opening the page…</Loading></div>}>{children}</Suspense></ErrorBoundary>
      </main>
      <aside ref={setRail} className="rail" aria-label="Evidence" hidden={!railOpen} />
    </div>
    <p className="visually-hidden" role="status" aria-live="polite">{message}</p>
  </ShellContext>
}
