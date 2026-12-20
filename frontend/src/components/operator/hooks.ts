import { useEffect, useState } from 'react'
import { OperatorApiError } from '../../api/operator'

/** Runs one loader with abort-on-unmount and expiry handling. */
export function useOperatorLoad<T>(load: (signal: AbortSignal) => Promise<T>, onExpired: () => void) {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [loading, setLoading] = useState(true)
  const [tick, setTick] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError(null)
    load(controller.signal).then(value => { if (!controller.signal.aborted) setData(value) })
      .catch((reason: unknown) => {
        if (controller.signal.aborted) return
        if (reason instanceof OperatorApiError && reason.unpaired) onExpired()
        else setError(reason)
      }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [load, onExpired, tick])
  return { data, error, loading, reload: () => setTick(value => value + 1), setData }
}

export function errorIsExpiry(reason: unknown): boolean {
  return reason instanceof OperatorApiError && reason.unpaired
}

/** One mutation at a time with explicit error state. An expired pairing clears the workspace. */
export function useAction(onExpired: () => void) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  async function run<T>(work: () => Promise<T>): Promise<T | undefined> {
    setBusy(true)
    setError(null)
    try {
      return await work()
    } catch (reason) {
      if (errorIsExpiry(reason)) onExpired()
      else setError(reason)
      return undefined
    } finally {
      setBusy(false)
    }
  }
  return { busy, error, run, clear: () => setError(null) }
}

export function shortDigest(value: string | null | undefined): string {
  return value ? value.slice(0, 12) + '…' : '—'
}
