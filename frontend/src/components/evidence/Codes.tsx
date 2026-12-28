import type { ReactNode } from 'react'
import { codeSentence, readCode } from './codeText'
import { visible } from './visible'

const SHOWN = 3

/** What limits a statement, in sentences. The recorded codes stay one click away. */
export function CodeList({ codes, limit = 50 }: { codes: readonly string[]; limit?: number }) {
  const unique = [...new Set(codes)]
  if (!unique.length) return null
  const raw = unique.filter(item => readCode(item).code)
  const list = <div className="codes">
    <ul>{unique.slice(0, limit).map(item => <li key={item}>{visible(codeSentence(item))}</li>)}</ul>
    {unique.length > limit ? <p className="muted">{unique.length - limit} more are not listed.</p> : null}
    {raw.length ? <Disclosure label={raw.length === 1 ? 'Recorded code' : 'Recorded codes'}><p className="code-names">{raw.map(item => <code key={item}>{visible(item)}</code>)}</p></Disclosure> : null}
  </div>
  // The count stays in view, so a long list never hides that there is one.
  return unique.length > SHOWN ? <Disclosure label={`What limits this (${unique.length})`}>{list}</Disclosure> : list
}

/** Detail that most readers skip. */
export function Disclosure({ label, children, open }: { label: ReactNode; children: ReactNode; open?: boolean }) {
  return <details className="disclosure" open={open}><summary>{label}</summary><div className="disclosure-body">{children}</div></details>
}
