import { useState, type ReactNode } from 'react'
import { Button } from './Button'
import { Dialog } from './Dialog'
import { ErrorNotice } from './states'
import { Digest } from './evidence'
import { TextArea } from './Field'

export type ApprovalRequest = {
  title: string
  /** What will happen, in one or two sentences. */
  effect: ReactNode
  /** Exact scope: paths, budget, destination. */
  scope: { label: string; value: ReactNode }[]
  /** What approval does not establish. Never leave this empty when something is unproven. */
  notProven: string[]
  digest: string
}

/**
 * One approval of one digest. Nothing is preselected, no key press in a text field approves, and a
 * digest that changes while the sheet is open must be reviewed again.
 */
export function ApprovalSheet({ request, busy, error, onApprove, onRequestChanges, onClose, approveLabel = 'Approve' }: {
  request: ApprovalRequest | null; busy: boolean; error?: unknown; approveLabel?: string
  onApprove: (digest: string) => void
  /** Omit when no route accepts requested changes. */
  onRequestChanges?: (text: string) => void
  onClose: () => void
}) {
  return <Dialog open={request !== null} title={request?.title ?? ''} onClose={onClose}>
    {request ? <Sheet request={request} busy={busy} error={error} onApprove={onApprove}
      onRequestChanges={onRequestChanges} onClose={onClose} approveLabel={approveLabel} /> : null}
  </Dialog>
}

function Sheet({ request, busy, error, onApprove, onRequestChanges, onClose, approveLabel }: {
  request: ApprovalRequest; busy: boolean; error?: unknown; approveLabel: string
  onApprove: (digest: string) => void; onRequestChanges?: (text: string) => void; onClose: () => void
}) {
  const [reviewed, setReviewed] = useState(request.digest)
  const [changes, setChanges] = useState('')
  const moved = reviewed !== request.digest
  return <div className="approval">
    <div>{request.effect}</div>
    <section><h3>Exact scope</h3>
      <dl className="record">{request.scope.map(item => <div key={item.label} style={{ display: 'contents' }}><dt>{item.label}</dt><dd>{item.value}</dd></div>)}
        <dt>Digest</dt><dd><Digest value={request.digest} label="approval digest" /></dd></dl>
    </section>
    <section><h3>Not proven</h3>
      {request.notProven.length ? <ul>{request.notProven.map(item => <li key={item}>{item}</li>)}</ul> : <p>The server reported nothing unproven.</p>}
    </section>
    {moved ? <div className="notice notice-warn" role="alert">
      <p>The request changed while this sheet was open. The scope above is the new one.</p>
      <Button onClick={() => setReviewed(request.digest)}>I have reviewed the new scope</Button>
    </div> : null}
    {error ? <ErrorNotice error={error} /> : null}
    {onRequestChanges ? <TextArea label="Requested changes" hint="Describe a different approach or scope. This does not approve anything."
      value={changes} onChange={event => setChanges(event.target.value)} rows={3} /> : null}
    <div className="dialog-actions">
      <Button variant="primary" busy={busy} disabled={moved} onClick={() => onApprove(request.digest)}>{approveLabel}</Button>
      {onRequestChanges ? <Button disabled={busy || !changes.trim()} onClick={() => onRequestChanges(changes.trim())}>Request changes</Button> : null}
      <Button variant="quiet" onClick={onClose}>Cancel</Button>
    </div>
  </div>
}
