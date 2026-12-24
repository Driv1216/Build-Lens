import { useContext, type ReactNode } from 'react'
import { Link, useLocation } from 'react-router'
import type { OperatorSession } from '../api/build'
import { ProjectContext } from '../project/context'
import { pageHref, pageOf } from '../routes'
import { Button, ErrorNotice, Loading, Panel } from '../ui'
import { PAIRING_SETTINGS, useSession } from './context'
import { PairForm } from './PairForm'

/**
 * Renders its children only while this browser is paired with the project in the address. Children
 * are keyed by project and pairing, so their state never outlives the session. Text that should
 * survive an expiry belongs in `useDraft`.
 */
export function SessionGate({ children }: { children: (session: OperatorSession, recheck: () => void) => ReactNode }) {
  const { state, recheck } = useSession()
  const scope = useContext(ProjectContext)
  const project = scope?.projectId
  switch (state.status) {
    case 'checking':
      return <Loading>Checking whether this browser is paired…</Loading>
    case 'error':
      return <ErrorNotice title="The pairing could not be checked." error={state.error} onRetry={recheck} />
    case 'disabled':
      return <Panel title="Turned off on this server">
        <div className="stack">
          <p>This page needs a paired browser, and no feature that uses pairing is enabled. Enable the one you need and restart the API:</p>
          <ul>{PAIRING_SETTINGS.map(name => <li key={name}><code>{name}=true</code></li>)}</ul>
        </div>
      </Panel>
    case 'unpaired':
    case 'expired':
      return <Panel title="Pair this browser">
        <div className="stack">
          {state.status === 'expired' ? <div className="notice notice-warn" role="alert"><p>The pairing ended, so its data was removed from this page. Unsent text is kept until you pair again.</p></div> : null}
          <PairForm project={project} />
        </div>
      </Panel>
    case 'paired':
      if (project && state.session.project !== project) return <WrongProject paired={state.session.project} />
      return <div key={`${state.session.project}/${state.generation}`} className="stack">{children(state.session, recheck)}</div>
  }
}

function WrongProject({ paired }: { paired: string }) {
  const { openPairing } = useSession()
  const scope = useContext(ProjectContext)
  const { pathname } = useLocation()
  const name = scope?.projects.find(item => item.id === paired)?.name
  return <Panel title="Paired with another project">
    <div className="stack">
      <p role="alert">This browser is paired with {name ? <strong>{name}</strong> : <code>{paired}</code>}. This page belongs to <strong>{scope?.project?.name ?? scope?.projectId}</strong>. A pairing covers one project.</p>
      <div className="row">
        <Link to={pageHref(paired, pageOf(pathname) ?? 'home')}>Switch to {name ?? 'the paired project'}</Link>
        <Button onClick={openPairing}>Pair with {scope?.project?.name ?? 'this project'}</Button>
      </div>
    </div>
  </Panel>
}
