import type { ReactNode } from 'react'

/** Text a model wrote. The dashed rule and the words travel with it wherever it appears. */
export function ModelText({ source, children }: { source?: ReactNode; children: ReactNode }) {
  return <div className="model-text">
    <p className="model-label"><strong>Model interpretation</strong>{source ? <> · {source}</> : null}</p>
    {children}
  </div>
}
