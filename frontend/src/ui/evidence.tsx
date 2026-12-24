import { useState } from 'react'
import { announce } from './announce'

export type ExhibitTarget = { locator: string; start?: number | null; end?: number | null }

function lines({ start, end }: ExhibitTarget): string {
  if (!start) return ''
  return end && end !== start ? ` lines ${start}–${end}` : ` line ${start}`
}

/** A numbered citation. Number exhibits in order of appearance on the page. */
export function ExhibitRef({ number, target, open = false, onOpen }: {
  number: number; target: ExhibitTarget; open?: boolean; onOpen: () => void
}) {
  return <button type="button" className="exhibit" aria-pressed={open} onClick={onOpen}
    aria-label={`Exhibit ${number}, ${target.locator}${lines(target)}`}>E{number}</button>
}

/** The first 12 characters, a copy button, and the full value on request. */
export function Digest({ value, label = 'digest' }: { value: string; label?: string }) {
  const [copied, setCopied] = useState(false)
  async function copy() {
    try {
      await navigator.clipboard.writeText(value)
      setCopied(true)
      announce(`Copied the ${label}.`)
    } catch {
      announce(`The ${label} could not be copied. Open it and select the text.`)
    }
  }
  return <span className="digest">
    <details><summary aria-label={`Show the full ${label}, ${value.slice(0, 12)}`}>{value.slice(0, 12)}</summary><code>{value}</code></details>
    <button type="button" onClick={() => void copy()} aria-label={`Copy the ${label}`}>{copied ? 'Copied' : 'Copy'}</button>
  </span>
}

/** Source text with line numbers. `cited` holds absolute line numbers. */
export function SourceLines({ text, start = 1, cited, label }: { text: string; start?: number; cited?: ReadonlySet<number>; label: string }) {
  return <pre className="source-lines" tabIndex={0} role="region" aria-label={label}><ol>
    {text.split(/\r\n|\r|\n/).map((line, index) => {
      const number = start + index
      return <li key={number} className={cited?.has(number) ? 'cited' : undefined}>
        <span aria-hidden="true">{number}</span><span>{line || ' '}</span></li>
    })}
  </ol></pre>
}
