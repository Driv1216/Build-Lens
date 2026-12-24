import type { Retained } from '../../api/planning'

/** Punctuation is escaped, so repository text cannot become Markdown structure. */
const escape = (value: string) => value.replace(/[\p{P}\p{S}]/gu, char => `&#${char.codePointAt(0)};`).replace(/\s+/g, ' ')

export function planMarkdown(retained: Retained): string {
  const { revision } = retained
  return [
    `# ${escape(revision.intent.objective)}`, '', `Revision ${revision.id}`, `Digest ${retained.digest}`, '',
    `Completeness ${revision.completeness} · Analytical validity ${revision.analytical_validity}`,
    `Freshness ${retained.freshness} · Approval ${retained.approval} · Evidence ${retained.evidence_verification}`,
    '', '## Requirements and constraints', '',
    ...[...revision.intent.requirements, ...revision.intent.constraints].map(item => `- ${escape(item.text)} (${item.hard ? 'required' : 'preference'})`),
    '', '## Strategies', '', ...revision.draft.strategies.flatMap(strategy => [
      `### ${escape(strategy.title)}${strategy.id === revision.draft.recommended ? ' · Proposed recommendation' : ''}`,
      '', escape(strategy.rationale), '',
      ...strategy.tradeoffs.map(item => `- Tradeoff · ${escape(item)}`),
      ...strategy.changes.map(item => `- Change · ${escape(item.target)} · ${escape(item.description)}`),
      ...strategy.risks.map(item => `- Risk · ${escape(item.title)} · ${escape(item.consequence)} · ${escape(item.uncertainty)}`),
      ...strategy.decisions.map(item => `- Decision · ${escape(item.question)} · ${escape(item.consequence)}`),
      ...strategy.tasks.flatMap(task => [`- ${escape(task.title)} (${task.phase})`,
        ...task.prerequisites.map(item => `  - ${item.kind} prerequisite · ${escape(item.task)} · ${escape(item.reason)}`),
        ...(task.verification ?? []).map(item => `  - Verify ${escape(item.target)} · ${escape(item.input)} · ${escape(item.expected)}`),
      ]), '',
    ]),
    ...revision.draft.decisions.map(item => `- Decision · ${escape(item.question)} · ${escape(item.consequence)}`),
    ...revision.draft.assumptions.map(item => `- Assumption · ${escape(item)}`),
    '## Verification obligations', '',
    ...revision.obligations.map(item => `- ${escape(item.target)} · ${escape(item.setup)} ${escape(item.assertion)} (${item.status})`),
    '', '## Evidence', '', ...revision.evidence.map(item => `- ${item.id} · ${escape(item.locator ?? item.key)} · ${item.replay}`),
    '', '## Coverage', '', ...revision.gaps.map(gap => `- ${escape(gap)}`),
  ].join('\n')
}

export function download(file: Blob, revision: string, format: 'json' | 'md') {
  const url = URL.createObjectURL(file)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `buildlens-plan-${revision}.${format}`
  anchor.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}
