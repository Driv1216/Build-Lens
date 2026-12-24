import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { activateSession, currentSession, revokeSession, type OperatorSession } from '../api/build'
import { ApiError, onUnpaired, setCsrf } from '../api/http'
import { keys } from '../api/keys'
import { Dialog } from '../ui/Dialog'
import { SessionContext, type SessionState, type SessionValue } from './context'
import { PairForm } from './PairForm'

type Answer =
  | { kind: 'paired'; session: OperatorSession; expiresAt: number }
  | { kind: 'unpaired'; disconnected?: boolean } | { kind: 'disabled' }

function accept(session: OperatorSession): Answer {
  setCsrf(session.csrf)
  return { kind: 'paired', session, expiresAt: Date.now() + session.expires_in_seconds * 1000 }
}

async function ask(signal: AbortSignal): Promise<Answer> {
  try {
    return accept(await currentSession(signal))
  } catch (reason) {
    if (reason instanceof ApiError && (reason.unpaired || reason.disabled)) {
      setCsrf(null)
      return { kind: reason.disabled ? 'disabled' : 'unpaired' }
    }
    throw reason
  }
}

/**
 * The one operator session of this tab. The cookie is HttpOnly; only the CSRF token is held, in
 * memory. When the session ends or moves to another project, every `['paired']` query is cancelled
 * and removed before anything can render it again.
 */
export function SessionProvider({ project, children }: {
  /** The project in the address, used for the pairing command. */
  project?: string; children: ReactNode
}) {
  const client = useQueryClient()
  const drafts = useRef(new Map<string, string>())
  const [pairing, setPairing] = useState(false)
  const [generation, setGeneration] = useState(0)
  const [ended, setEnded] = useState<string | null>(null)
  const query = useQuery({ queryKey: keys.session, queryFn: ({ signal }) => ask(signal), refetchOnWindowFocus: true, structuralSharing: false })
  const answer = query.data

  const purge = useCallback(() => {
    void client.cancelQueries({ queryKey: keys.allPaired })
    client.removeQueries({ queryKey: keys.allPaired })
  }, [client])

  // A session that disappears without a disconnect has expired: remember whose it was.
  const heldProject = answer?.kind === 'paired' ? answer.session.project : null
  const [held, setHeld] = useState<string | null>(null)
  if (heldProject !== held) {
    setHeld(heldProject)
    if (held && answer?.kind === 'unpaired' && !answer.disconnected) setEnded(held)
    if (heldProject) setEnded(null)
  }
  const previous = useRef<string | null>(null)
  useEffect(() => {
    if (previous.current && previous.current !== heldProject) purge()
    previous.current = heldProject
  }, [heldProject, purge])

  const recheck = useCallback(() => { void client.invalidateQueries({ queryKey: keys.session }) }, [client])
  useEffect(() => onUnpaired(recheck), [recheck])

  const expiresAt = answer?.kind === 'paired' ? answer.expiresAt : null
  useEffect(() => {
    if (expiresAt === null) return
    const timer = window.setTimeout(() => {
      setCsrf(null)
      client.setQueryData<Answer>(keys.session, { kind: 'unpaired' })
    }, Math.max(0, expiresAt - Date.now()))
    return () => window.clearTimeout(timer)
  }, [expiresAt, client])

  const pair = useCallback(async (code: string) => {
    const session = await activateSession(code.trim())
    await client.cancelQueries({ queryKey: keys.session })
    purge()
    const last = held ?? ended
    if (last && last !== session.project) drafts.current.clear()
    setGeneration(value => value + 1)
    client.setQueryData<Answer>(keys.session, accept(session))
    // A server that requires pairing for every route refused these before. Ask again.
    void client.invalidateQueries({ predicate: query => query.state.error instanceof ApiError && query.state.error.unpaired })
  }, [client, purge, held, ended])

  const csrf = answer?.kind === 'paired' ? answer.session.csrf : null
  const unpair = useCallback(async () => {
    if (!csrf) return
    try {
      await revokeSession(csrf)
    } finally {
      // Clear this tab even when the server did not answer: the cookie expires on its own.
      setCsrf(null)
      drafts.current.clear()
      client.setQueryData<Answer>(keys.session, { kind: 'unpaired', disconnected: true })
      purge()
    }
  }, [client, csrf, purge])

  // The session object keeps its identity while the same pairing is refreshed.
  const latest = answer?.kind === 'paired' ? answer.session : null
  const [session, setSession] = useState(latest)
  if (latest?.csrf !== session?.csrf || latest?.project !== session?.project) setSession(latest)

  const state = useMemo<SessionState>(() => {
    if (!answer) return query.error ? { status: 'error', error: query.error } : { status: 'checking' }
    if (answer.kind === 'disabled') return { status: 'disabled' }
    if (answer.kind === 'unpaired') return ended ? { status: 'expired', project: ended } : { status: 'unpaired' }
    return { status: 'paired', session: session ?? answer.session, expiresAt: answer.expiresAt, generation }
  }, [answer, query.error, session, ended, generation])

  const value = useMemo<SessionValue>(() => ({
    state, pair, unpair, recheck, openPairing: () => setPairing(true),
    get drafts() { return drafts.current },
  }), [state, pair, unpair, recheck])

  return <SessionContext value={value}>
    {children}
    <Dialog open={pairing} title="Pair this browser" onClose={() => setPairing(false)}>
      <PairForm project={project} onPaired={() => setPairing(false)} />
    </Dialog>
  </SessionContext>
}
