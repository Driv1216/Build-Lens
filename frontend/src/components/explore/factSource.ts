import type { Tier } from '../../api/architecture'
import type { EntityDetail, Fact } from '../../api/semantic'
import { excerpt, lineSet } from '../evidence/excerpt'
import type { ExhibitSource } from '../evidence/Exhibit'

/** A pattern is an interpretation of syntax, so it is never shown as an observation. */
export const BASIS: Record<Fact['basis'], { tier: Tier; short: string; sentence: string }> = {
  parsed: { tier: 'observed', short: 'Parsed', sentence: 'Read directly from the parsed source.' },
  pattern_with_local_evidence: { tier: 'derived', short: 'Pattern with local evidence', sentence: 'A recognised pattern. Other code in the same file supports it.' },
  pattern_only: { tier: 'inferred', short: 'Pattern only', sentence: 'The shape of the code matches a pattern. At least one supporting check is missing.' },
}

export const factKey = (fact: Fact) => `fact:${fact.fact_digest.slice(0, 16)}`

/** The renderer writes the lines of a fact into its text. A fact about a whole file has none. */
function factLines(fact: Fact): [number, number] | null {
  const match = /\blines? (\d+)(?:–(\d+))?/.exec(fact.rendered_text)
  return match ? [Number(match[1]), Number(match[2] ?? match[1])] : null
}

export function factSource(detail: EntityDetail, fact: Fact): ExhibitSource | null {
  const locator = fact.source_refs[0]?.locator ?? detail.entity.locator
  const lines = factLines(fact)
  if (!lines) return null
  const [start, end] = lines
  const same = locator === detail.entity.locator
  const chunk = same ? detail.evidence.find(item => item.start_line <= start && item.end_line >= start) : undefined
  if (!chunk) return { locator, start, end, missing: same ? 'These lines are not among the stored parts of this entity.' : 'Open the other entity to read this source.' }
  if (chunk.content === null || chunk.verified === false) return { locator, start, end, missing: 'The stored text failed verification, so it is withheld.' }
  return { locator, start, end, ...excerpt(chunk.content, chunk.start_line, start, end), cited: lineSet(start, end) }
}

export function factGaps(detail: EntityDetail, fact: Fact): string[] {
  return [
    ...(fact.verification && fact.verification !== 'verified' ? [fact.verification] : []),
    ...(fact.derived.unmet ?? []).map(item => `The check “${item.replaceAll('_', ' ')}” is not met.`),
    ...detail.entity.limitations,
  ]
}
