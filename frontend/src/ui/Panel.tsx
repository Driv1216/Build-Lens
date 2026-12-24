import { useId, type ReactNode } from 'react'

/** A headed region under a hairline rule. */
export function Panel({ title, actions, level = 2, children, className }: {
  title: ReactNode; actions?: ReactNode; level?: 2 | 3; children: ReactNode; className?: string
}) {
  const id = useId()
  const Heading = level === 2 ? 'h2' : 'h3'
  return <section className={['panel', className].filter(Boolean).join(' ')} aria-labelledby={id}>
    <div className="panel-head"><Heading id={id}>{title}</Heading>{actions ? <div className="row">{actions}</div> : null}</div>
    {children}
  </section>
}

/** One statement with its standing in the margin: a TierMark, a StatusWord or a short label. */
export function MarginRow({ margin, children, as: Tag = 'div' }: { margin: ReactNode; children: ReactNode; as?: 'div' | 'li' }) {
  return <Tag className="margin-row"><div className="margin">{margin}</div><div>{children}</div></Tag>
}
