import { useId, useRef, type KeyboardEvent, type ReactNode } from 'react'
import { useSearchParams } from 'react-router'

export type Tab = { id: string; label: ReactNode; content: () => ReactNode }

/**
 * The full tab pattern: arrow keys, Home, End, linked panels. The selection lives in the URL under
 * `param`; the first tab is the default and leaves the URL clean. Only the open panel renders.
 */
export function Tabs({ label, tabs, param = 'tab' }: { label: string; tabs: Tab[]; param?: string }) {
  const id = useId()
  const [params, setParams] = useSearchParams()
  const buttons = useRef(new Map<string, HTMLButtonElement>())
  const current = tabs.find(tab => tab.id === params.get(param)) ?? tabs[0]

  function select(tab: Tab, replace: boolean) {
    setParams(previous => {
      const next = new URLSearchParams(previous)
      if (tab === tabs[0]) next.delete(param)
      else next.set(param, tab.id)
      return next
    }, { replace })
  }
  function onKeyDown(event: KeyboardEvent) {
    const index = tabs.indexOf(current)
    const target = { ArrowRight: (index + 1) % tabs.length, ArrowLeft: (index - 1 + tabs.length) % tabs.length, Home: 0, End: tabs.length - 1 }[event.key]
    if (target === undefined) return
    event.preventDefault()
    select(tabs[target], true)
    buttons.current.get(tabs[target].id)?.focus()
  }
  return <div>
    <div className="tablist" role="tablist" aria-label={label} onKeyDown={onKeyDown}>
      {tabs.map(tab => <button key={tab.id} type="button" role="tab" id={`${id}-${tab.id}`}
        ref={node => { if (node) buttons.current.set(tab.id, node); else buttons.current.delete(tab.id) }}
        aria-selected={tab === current} aria-controls={tab === current ? `${id}-panel` : undefined}
        tabIndex={tab === current ? 0 : -1} onClick={() => select(tab, false)}>{tab.label}</button>)}
    </div>
    <div className="tabpanel" role="tabpanel" id={`${id}-panel`} aria-labelledby={`${id}-${current.id}`} tabIndex={0}>{current.content()}</div>
  </div>
}
