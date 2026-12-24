import { useContext, useEffect, useRef, type ReactNode } from 'react'
import { useLocation } from 'react-router'
import { ProjectContext } from '../project/context'
import { useShell } from './context'

/**
 * The frame of every page: one h1, the document title, and focus on the heading after a
 * navigation. Give at most one primary action.
 */
export function Page({ title, description, actions, children, className }: {
  title: string; description?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string
}) {
  const heading = useRef<HTMLHeadingElement>(null)
  const shell = useShell()
  const { pathname } = useLocation()
  const name = useContext(ProjectContext)?.project?.name
  useEffect(() => { document.title = [title, name, 'BuildLens'].filter((part, index, all) => part && all.indexOf(part) === index).join(' · ') }, [title, name])
  useEffect(() => { if (shell?.takeFocusRequest(pathname)) heading.current?.focus({ preventScroll: true }) }, [shell, pathname])
  return <div className={['page', className].filter(Boolean).join(' ')}>
    <header className="page-head">
      <div><h1 ref={heading} tabIndex={-1}>{title}</h1>{description ? <div className="page-description">{description}</div> : null}</div>
      {actions ? <div className="row">{actions}</div> : null}
    </header>
    {children}
  </div>
}
