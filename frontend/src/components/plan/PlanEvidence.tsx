import { useState } from 'react'
import { verifyImpact } from '../../api/impact'
import { processingChunk } from '../../api/processing'
import { getToolReceipt, readPlanFile } from '../../api/planning'
import type { Evidence, PlanContent } from '../../api/planning'
import { useLatestRequest, useRequest } from '../architecture/useRequest'

export function PlanEvidence({ content, project, selected, select }: {
  content: PlanContent; project: string; selected: string; select: (id: string) => void
}) {
  const snapshot = content.intent.snapshot_id
  const evidence = content.evidence.find(item => item.id === selected)
  return <aside className="plan-inspector card" aria-labelledby="plan-evidence-heading">
    <h2 id="plan-evidence-heading">Evidence inspector</h2>
    <label>Observation
      <select value={selected} onChange={event => select(event.target.value)}>
        <option value="">Select evidence</option>
        {content.evidence.map(item => <option key={item.id} value={item.id}>
          {item.locator ?? item.kind} · {item.kind.replaceAll('_', ' ')}
        </option>)}
      </select>
    </label>
    {evidence && <Observation key={evidence.id} evidence={evidence} project={project} snapshot={snapshot}
      projection={content.analysis.find(item => item.evidence_ids.includes(evidence.id))} />}
    <details>
      <summary>Tool activity ({content.receipts.length})</summary>
      <ReceiptList project={project} snapshot={snapshot} ids={content.receipts} />
    </details>
  </aside>
}

function Observation({ evidence, project, snapshot, projection }: {
  evidence: Evidence; project: string; snapshot: string; projection?: PlanContent['analysis'][number]
}) {
  const [source, setSource] = useState('')
  const [error, setError] = useState('')
  const latest = useLatestRequest()
  const receipt = useRequest(signal => getToolReceipt(project, snapshot, evidence.receipt, signal),
    [project, snapshot, evidence.receipt])
  const native = projection?.relationships?.find(item => item.key === evidence.key)
    ?? projection?.facts?.find(item => item.id === evidence.key)
  const processing = evidence.authority.processing
  const isChunk = evidence.kind === 'chunk' && typeof processing === 'string'
  const isImpact = evidence.kind === 'impact_report' && evidence.replay === 'native'
  return <>
    <p><strong>{evidence.kind.replaceAll('_', ' ')}</strong> · {evidence.replay.replaceAll('_', ' ')}</p>
    {evidence.locator && <code>{evidence.locator}{evidence.line ? `:${evidence.line}` : ''}</code>}
    <p className="plan-wrap"><code>{evidence.digest ?? evidence.key}</code></p>
    {evidence.observation && <p>{evidence.observation}</p>}
    {native && <details><summary>Exact retained observation</summary>
      <pre className="plan-code">{JSON.stringify(native, null, 2)}</pre>
    </details>}
    <details><summary>Producer authority</summary><pre className="plan-code">
      {JSON.stringify(evidence.authority, null, 2)}
    </pre></details>
    {(isChunk || isImpact || evidence.locator) && <p><button type="button" onClick={() => {
      setError('')
      setSource('')
      void latest.run(
        async signal => {
          if (isImpact) return JSON.stringify(await verifyImpact(project, evidence.key, signal), null, 2)
          if (isChunk) {
            const chunk = await processingChunk(project, snapshot, evidence.key, processing, signal)
            if (chunk.content_hash !== evidence.digest || chunk.content == null) {
              throw new Error('The retained chunk does not match the evidence.')
            }
            return chunk.content
          }
          return readPlanFile(project, snapshot, evidence.locator!, evidence.line ?? 1, signal)
        },
        setSource, reason => setError(String(reason)),
      )
    }}>{isImpact ? 'Verify exact saved Impact report' : isChunk ? 'Open retained source chunk' : 'Open fingerprint-checked source'}</button></p>}
    {error && <p role="alert">{error}</p>}
    {source && <pre className="plan-code">{source}</pre>}
    {receipt.value && <><p>{receipt.value.name} · {receipt.value.outcome}</p>
      <ul>{receipt.value.gaps.map(gap => <li key={gap}>{gap.replaceAll('_', ' ').toLowerCase()}</li>)}</ul>
    </>}
    {receipt.error && <p role="alert">{receipt.error}</p>}
  </>
}

function ReceiptList({ project, snapshot, ids }: { project: string; snapshot: string; ids: string[] }) {
  const [id, setId] = useState('')
  const receipt = useRequest(signal => id ? getToolReceipt(project, snapshot, id, signal) : Promise.resolve(null),
    [project, snapshot, id])
  if (ids.length === 0) return <p>No tool invocations recorded.</p>
  return <>
    <label>Invocation
      <select value={id} onChange={event => setId(event.target.value)}>
        <option value="">Select invocation</option>
        {ids.map((item, index) => <option key={item} value={item}>{index + 1} · {item.slice(0, 8)}</option>)}
      </select>
    </label>
    {receipt.value && <p>{receipt.value.name} · {receipt.value.outcome} · {receipt.value.elapsed_ms} ms
      {receipt.value.code ? ` · ${receipt.value.code}` : ''}</p>}
    {receipt.error && <p role="alert">{receipt.error}</p>}
  </>
}
