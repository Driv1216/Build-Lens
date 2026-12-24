import { createContext, useContext, useRef, useState } from 'react'
import type { OperatorSession } from '../api/build'

export type SessionState =
  | { status: 'checking' }
  /** No feature that uses pairing is enabled on the server. */
  | { status: 'disabled' }
  | { status: 'unpaired' }
  /** This tab held a session for `project` and it ended. */
  | { status: 'expired'; project: string }
  | { status: 'paired'; session: OperatorSession; expiresAt: number; generation: number }
  | { status: 'error'; error: unknown }

export type SessionValue = {
  state: SessionState
  pair: (code: string) => Promise<void>
  unpair: () => Promise<void>
  /** Ask the server again. Call it when a route refuses the session. */
  recheck: () => void
  openPairing: () => void
  drafts: Map<string, string>
}

export const SessionContext = createContext<SessionValue | null>(null)

export function useSession(): SessionValue {
  const value = useContext(SessionContext)
  if (!value) throw new Error('useSession needs a SessionProvider')
  return value
}

/**
 * Text that survives an expired session. It stays in memory, is restored after pairing the same
 * project again, and is dropped on disconnect or when another project is paired.
 */
export function useDraft(name: string, initial = ''): [string, (value: string) => void] {
  const { drafts } = useSession()
  const store = useRef(drafts)
  const [value, setValue] = useState(() => drafts.get(name) ?? initial)
  return [value, next => {
    setValue(next)
    if (next) store.current.set(name, next)
    else store.current.delete(name)
  }]
}

/** The settings that make pairing available. The server does not say which one is missing. */
export const PAIRING_SETTINGS = [
  'BUILDLENS_BUILD_ENABLED', 'BUILDLENS_KNOWLEDGE_ENABLED', 'BUILDLENS_OBSERVABILITY_ENABLED',
  'BUILDLENS_EXTERNAL_CONNECTIONS_ENABLED', 'BUILDLENS_SKILLS_ENABLED', 'BUILDLENS_REVIEWS_ENABLED',
]
