import type { Family, PlanContent, Retained } from '../../api/planning'
import type { Tone } from '../../ui'

export const FAMILIES: [Family, string][] = [
  ['other', 'General'], ['interface', 'Interface'], ['api', 'API'], ['database', 'Database'], ['architecture', 'Architecture'], ['security', 'Security'],
]
export const familyText = (value: Family) => FAMILIES.find(item => item[0] === value)?.[1] ?? value

/** Where a working plan stands, and what that means for the reader. */
export const STATUS: Record<string, { tone: Tone; text: string; reason: string }> = {
  new: { tone: 'none', text: 'Not started', reason: 'Nothing has been read yet. Collecting evidence reads this snapshot and asks no model.' },
  prepared: { tone: 'none', text: 'Evidence collected', reason: 'No strategy exists yet. Ask a model for one, or supply your own.' },
  draft: { tone: 'warn', text: 'Working draft', reason: 'It can still change. Publish it to keep an exact revision, which can then be approved.' },
  awaiting_outbound: { tone: 'warn', text: 'Waiting for your approval', reason: 'A request to a model is prepared. Nothing has been sent.' },
  published: { tone: 'ok', text: 'Published', reason: 'The latest revision is stored and does not change any more.' },
  expired: { tone: 'warn', text: 'Expired', reason: 'The working draft was left too long. Published revisions stay.' },
  cancelled: { tone: 'warn', text: 'Cancelled', reason: 'Work on this draft was stopped. Published revisions stay.' },
  stale: { tone: 'warn', text: 'Out of date', reason: 'The code was analysed again after the evidence was collected. Start a new plan, or revise a published one.' },
}

export function revisionStanding(retained: Retained): { tone: Tone; text: string; reason: string } {
  const { completeness, analytical_validity } = retained.revision
  if (retained.freshness !== 'current') return { tone: 'warn', text: 'Out of date', reason: 'The code was analysed again after this revision was made. It cannot be approved or built. Revise it first.' }
  if (completeness === 'complete_for_scope' && analytical_validity === 'consistent_for_encoded_scope') {
    return { tone: 'ok', text: 'Complete for what was asked', reason: 'No open point was found in what could be checked. Text that only describes something was not checked.' }
  }
  return { tone: 'warn', text: 'Published with open points', reason: analytical_validity === 'qualified' ? 'Some checks failed or could not be decided. Read the findings before you approve it.' : 'Some evidence or checks are still missing. Read the findings before you approve it.' }
}

export const ASSESSMENT: Record<string, { tone: Tone; text: string }> = {
  incompatible: { tone: 'fail', text: 'Conflicts with a check' }, conditional: { tone: 'warn', text: 'Has open points' }, eligible_for_review: { tone: 'ok', text: 'Ready to be reviewed' },
}
export const OBLIGATION: Record<string, { tone: Tone; text: string }> = {
  planned: { tone: 'none', text: 'Planned' }, unresolved: { tone: 'warn', text: 'Open' }, conditional: { tone: 'warn', text: 'Conditional' },
}
export const PHASES: Record<string, string> = { implementation: 'Implement', integration: 'Integrate', deployment: 'Deploy' }

/** The model that answered, when one did. A draft supplied by hand afterwards cannot be told apart. */
export function author(content: PlanContent): string | null {
  const call = content.provider_activity?.filter(item => item.status === 'completed').at(-1)
  return call ? call.returned_model || call.model : null
}

export const AUTHORITY: Record<string, string> = { manifest: 'files', structure: 'structure', catalog: 'catalog', architecture: 'architecture model', flow: 'flow model', processing: 'stored source', embeddings: 'embeddings' }
