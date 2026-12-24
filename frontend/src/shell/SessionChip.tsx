import { useEffect, useState } from 'react'
import { useProject } from '../project/context'
import { useSession } from '../session/context'
import { Button, ErrorNotice, Popover } from '../ui'

function useNow(interval: number): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), interval)
    return () => window.clearInterval(timer)
  }, [interval])
  return now
}

/** The pairing in the top bar. Nothing is shown when the server has pairing turned off. */
export function SessionChip() {
  const { state, unpair, openPairing } = useSession()
  const { projectId, projects } = useProject()
  const now = useNow(15_000)
  const [error, setError] = useState<unknown>(null)
  if (state.status === 'unpaired' || state.status === 'expired') return <Button onClick={openPairing} aria-label="Not paired. Pair this browser">Not paired</Button>
  if (state.status !== 'paired') return null
  const minutes = Math.max(0, Math.ceil((state.expiresAt - now) / 60_000))
  const name = projects.find(item => item.id === state.session.project)?.name
  const elsewhere = state.session.project !== projectId
  return <Popover align="end" label={elsewhere ? 'Paired elsewhere' : `Paired ${minutes}m`} name={elsewhere ? undefined : `Paired ${minutes}m left`}>
    {close => <div className="stack">
      <p>This browser is paired with {name ? <strong>{name}</strong> : <code>{state.session.project}</code>} for {minutes === 1 ? 'one more minute' : `${minutes} more minutes`}.</p>
      {error ? <ErrorNotice error={error} title="The server did not confirm the disconnect. This tab forgot the session." /> : null}
      <div className="row">
        {elsewhere ? <Button onClick={() => { close(); openPairing() }}>Pair with this project</Button> : null}
        <Button onClick={() => { unpair().then(close, setError) }}>Disconnect</Button>
      </div>
    </div>}
  </Popover>
}

/** Shown for the last two minutes of a session. */
export function ExpiryWarning() {
  const { state, openPairing } = useSession()
  const now = useNow(5000)
  if (state.status !== 'paired') return null
  const left = state.expiresAt - now
  if (left > 120_000 || left <= 0) return null
  return <div className="shell-notice" role="status"><p>The browser pairing ends in {left > 60_000 ? 'two minutes' : 'less than a minute'}. Pair again to keep working. Unsent text is kept.</p>
    <Button onClick={openPairing}>Pair again</Button></div>
}
