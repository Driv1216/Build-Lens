export function lineSet(start: number, end: number): Set<number> {
  const lines = new Set<number>()
  for (let line = start; line <= Math.min(end, start + 5000); line += 1) lines.add(line)
  return lines
}

/** The cited lines with a little context. A long file stays readable beside the page. */
export function excerpt(text: string, textStart: number, from: number, to: number, context = 4): { text: string; textStart: number } {
  const lines = text.replace(/\r?\n$/, '').split(/\r\n|\r|\n/)
  const first = Math.max(0, from - textStart - context)
  const last = Math.min(lines.length, to - textStart + 1 + context)
  return { text: lines.slice(first, last).join('\n'), textStart: textStart + first }
}
