import { createContext, useContext } from 'react'
import { useSearchParams } from 'react-router'

export type Changes = Record<string, string | null>

/** Page state in the address. Selections add history; defaults and typing pass `replace`. */
export function useAddress(): [URLSearchParams, (changes: Changes, options?: { replace?: boolean }) => void] {
  const [params, setParams] = useSearchParams()
  return [params, (changes, options) => setParams(previous => {
    const next = new URLSearchParams(previous)
    for (const [key, value] of Object.entries(changes)) {
      if (value) next.set(key, value)
      else next.delete(key)
    }
    return next
  }, options)]
}

/** Several records on one page may number their evidence alike. Each gets a scope, so only one opens. */
const Scope = createContext('')
export const ExhibitScope = Scope.Provider

/** The one open exhibit. Its key is in the address under `evidence`. Older links may use `alias`. */
export function useExhibit(alias?: string): { open: string | null; show: (key: string) => void; close: () => void } {
  const [params, change] = useAddress()
  const scope = useContext(Scope)
  const prefix = scope && `${scope}/`
  const raw = params.get('evidence') ?? (alias && !scope ? params.get(alias) : null)
  const open = raw?.startsWith(prefix) ? raw.slice(prefix.length) : null
  const clear: Changes = alias ? { evidence: null, [alias]: null } : { evidence: null }
  return {
    open,
    show: key => change(key === open ? clear : { ...clear, evidence: prefix + key }),
    close: () => change(clear),
  }
}
