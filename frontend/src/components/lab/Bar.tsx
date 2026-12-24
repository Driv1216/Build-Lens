/** A length beside the number it repeats. Never drawn for a missing value. */
export function Bar({ value, of }: { value: number; of: number }) {
  return <span className="lab-bar" aria-hidden="true"><i style={{ width: `${of > 0 ? Math.min(100, Math.max(0, value / of * 100)) : 0}%` }} /></span>
}
