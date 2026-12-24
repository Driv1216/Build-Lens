import { useState, type FormEvent } from 'react'
import { ApiError } from '../api/http'
import { Button, ErrorNotice, TextField } from '../ui'
import { useSession } from './context'

/** The exact terminal command, then the single-use code it prints. The code is never kept. */
export function PairForm({ project, onPaired }: { project?: string; onPaired?: () => void }) {
  const { pair } = useSession()
  const [code, setCode] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  async function submit(event: FormEvent) {
    event.preventDefault()
    if (busy) return
    setBusy(true); setError(null)
    try {
      await pair(code)
      onPaired?.()
    } catch (reason) {
      setError(reason instanceof ApiError && reason.kind !== 'offline' && !reason.disabled
        ? new Error('That code was not accepted. Codes work once and expire after two minutes. Issue a new one.') : reason)
    } finally {
      setCode('')
      setBusy(false)
    }
  }
  return <form className="stack" onSubmit={event => void submit(event)}>
    <p>Run this in your terminal. It prints a code that works once, for two minutes, for one project.</p>
    <pre tabIndex={0} aria-label="Pairing command">buildlens build pair {project ?? '<project ID>'}</pre>
    {error ? <ErrorNotice error={error} /> : null}
    <TextField label="Pairing code" type="password" autoComplete="one-time-code" required maxLength={128} evidence
      value={code} onChange={event => setCode(event.target.value)} />
    <div><Button type="submit" variant="primary" busy={busy}>Pair browser</Button></div>
  </form>
}
