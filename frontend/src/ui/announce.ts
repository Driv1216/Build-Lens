/** The one polite live region. The shell renders it; anything may announce a finished result. */
type Listener = (message: string) => void
const listeners = new Set<Listener>()

export function announce(message: string): void { listeners.forEach(listener => listener(message)) }

export function onAnnounce(listener: Listener): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}
