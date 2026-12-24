import type { ReactNode } from 'react'
import type { Tier } from '../api/architecture'

const TIER_WORDS: Record<Tier, string> = { observed: 'Observed', derived: 'Derived', inferred: 'Inferred', unknown: 'Unknown' }

/** Provenance: a shape plus its word. Never coloured by status. */
export function TierMark({ tier }: { tier: Tier }) {
  return <span className="tier"><span className={`tier-shape tier-shape-${tier}`} aria-hidden="true" />{TIER_WORDS[tier]}</span>
}

export type Tone = 'ok' | 'warn' | 'fail' | 'none'

/** A status in words. Colour repeats the meaning and never carries it alone. */
export function StatusWord({ tone, children }: { tone: Tone; children: ReactNode }) {
  return <span className={`status-word tone-${tone}`}>{children}</span>
}

/** A conclusion: the status word, one sentence of reason, and how many gaps limit it. */
export function Verdict({ tone, status, reason, gaps, children }: {
  tone: Tone; status: string; reason: ReactNode; gaps: number; children?: ReactNode
}) {
  return <div className={`verdict verdict-${tone}`}>
    <p className={`verdict-word tone-${tone}`}>{status}</p>
    <p>{reason}</p>
    <p className="muted">{gaps === 0 ? 'No recorded gaps.' : `${gaps} recorded gap${gaps === 1 ? '' : 's'} limit this.`}</p>
    {children}
  </div>
}
