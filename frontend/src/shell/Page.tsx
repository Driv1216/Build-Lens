import { useContext, useEffect, useRef, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { NavLink, useLocation } from 'react-router'
import { ProjectContext } from '../project/context'
import { pageHref, pageOf, toolOf } from '../routes'
import { useShell } from './context'

/** The one h1 of a page, in the bar above it. It sets the document title and takes the focus after a navigation. */
export function PageTitle({ title, children }: { title: string; children?: ReactNode }) {
  const heading = useRef<HTMLHeadingElement>(null)
  const shell = useShell()
  const { pathname } = useLocation()
  const name = useContext(ProjectContext)?.project?.name
  const target = shell?.head
  useEffect(() => { document.title = [title, name, 'BuildLens'].filter((part, index, all) => part && all.indexOf(part) === index).join(' · ') }, [title, name])
  useEffect(() => { if (heading.current && shell?.takeFocusRequest(pathname)) heading.current.focus({ preventScroll: true }) }, [shell, target, pathname])
  const content = <><h1 ref={heading} tabIndex={-1}>{title}</h1>{children}</>
  return !shell ? content : target ? createPortal(content, target) : null
}

/** The pages of a tool that has more than one, as tabs. */
function ToolPages() {
  const { pathname } = useLocation()
  const scope = useContext(ProjectContext)
  const tool = toolOf(pageOf(pathname))
  if (!scope || !tool || tool.pages.length < 2) return null
  return <nav className="tablist" aria-label={tool.label}>{tool.pages.map(page =>
    <NavLink key={page.id} to={pageHref(scope.projectId, page.id, { snapshot: scope.pinned ? scope.snapshotId : undefined })}>{page.label}</NavLink>)}</nav>
}

/** The frame of every page: its title, what it is for, and its content. Give at most one primary action. */
export function Page({ title, description, actions, children, className }: {
  title: string; description?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string
}) {
  return <div className={['page', className].filter(Boolean).join(' ')}>
    <PageTitle title={title} />
    <ToolPages />
    {description || actions ? <header className="page-head">
      {description ? <div className="page-description">{description}</div> : null}
      {actions ? <div className="row">{actions}</div> : null}
    </header> : null}
    {children}
  </div>
}
