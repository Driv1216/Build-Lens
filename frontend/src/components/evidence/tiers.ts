import type { Tier } from '../../api/architecture'

/** What each evidence tier rests on, in one sentence. */
export const TIER_BASIS: Record<Tier, string> = {
  observed: 'Written in the source.',
  derived: 'Follows from the source by a fixed rule.',
  inferred: 'Rests on an assumption, listed under the limits.',
  unknown: 'The target could not be determined.',
}
