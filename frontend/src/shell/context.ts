import { createContext, useContext } from 'react'

export type ShellValue = {
  /** Where an open EvidenceRail renders. */
  rail: HTMLElement | null
  setRailOpen: (open: boolean) => void
  /** True once per address reached by an in-app navigation: its heading takes the focus. */
  takeFocusRequest: (path: string) => boolean
}
export const ShellContext = createContext<ShellValue | null>(null)
export const useShell = () => useContext(ShellContext)
