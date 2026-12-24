const stamp = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' })

export const when = (value: string) => stamp.format(new Date(value))
export const words = (value: string) => value.replaceAll('_', ' ')
export const sentence = (value: string) => { const text = words(value); return text.charAt(0).toUpperCase() + text.slice(1) }
export const plural = (count: number, one: string, many = `${one}s`) => `${count.toLocaleString()} ${count === 1 ? one : many}`

/** A missing number is not a zero. */
export function measured(value: number | null | undefined, digits?: number, unit = ''): string {
  if (value === null || value === undefined || Number.isNaN(value)) return 'not measured'
  return `${digits === undefined ? value.toLocaleString() : value.toFixed(digits)}${unit}`
}

export function lineRange(start: number | null | undefined, end: number | null | undefined): string {
  if (!start) return ''
  return end && end !== start ? `lines ${start}–${end}` : `line ${start}`
}
