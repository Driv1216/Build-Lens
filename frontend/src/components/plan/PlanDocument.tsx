import { useState } from 'react'
import type { PlanContent, Retained } from '../../api/planning'

const sections = ['Strategy', 'Tasks', 'Verification', 'Findings'] as const

export function PlanDocument({ content, retained, inspect }: {
  content: PlanContent; retained: Retained | null; inspect: (id: string) => void
}) {
  const [section, setSection] = useState<(typeof sections)[number]>('Strategy')
  const evidence = (ids: string[]) => ids.slice(0, 8).map(id =>
    <button key={id} type="button" className="plan-reference" onClick={() => inspect(id)}>
      {content.evidence.find(item => item.id === id)?.locator ?? id}
    </button>)
  const selected = [...content.draft.strategies].sort((a, b) =>
    Number(b.id === content.draft.recommended) - Number(a.id === content.draft.recommended))
  return <section className="card plan-document" aria-labelledby="plan-document-heading">
    <header>
      <h2 id="plan-document-heading">{content.intent.objective}</h2>
      {retained && <p className="note">
        {retained.revision.completeness.replaceAll('_', ' ')} · {retained.revision.analytical_validity.replaceAll('_', ' ')} · {retained.freshness} · {retained.approval}
      </p>}
      <details><summary>Requirements and constraints</summary>
        <ul>{[...content.intent.requirements, ...content.intent.constraints].map(item =>
          <li key={item.id}>{item.text} <span className="note">· {item.family}{item.hard ? ' · required' : ''}</span></li>)}</ul>
      </details>
    </header>
    <nav className="plan-tabs" aria-label="Planning views">{sections.map(tab =>
      <button key={tab} type="button" aria-pressed={section === tab} onClick={() => setSection(tab)}>{tab}</button>)}</nav>
    {section === 'Strategy' && <>
      {selected.length === 0 && <p className="note">The evidence brief is available. Add a strategy draft or use configured generation.</p>}
      {selected.map(strategy => <article className="plan-section" key={strategy.id}>
        <h3>{strategy.title}{strategy.id === content.draft.recommended ? ' · Proposed recommendation' : ''}</h3>
        <p className="note">{content.assessments?.find(item => item.strategy === strategy.id)?.status.replaceAll('_', ' ')}</p>
        <p>{strategy.rationale}</p>
        {strategy.tradeoffs.length > 0 && <ul>{strategy.tradeoffs.map(item => <li key={item}>{item}</li>)}</ul>}
        {strategy.changes.map(change => <p key={change.id}>
          <strong>{change.target}</strong> · {change.description} {evidence(change.evidence)}
        </p>)}
        {strategy.risks.map(risk => <p key={risk.title}><strong>{risk.title} · {risk.severity}</strong>
          {' '}{risk.consequence} {risk.uncertainty} {evidence(risk.evidence)}</p>)}
        {strategy.decisions.map(decision => <p key={decision.id}><strong>{decision.question}</strong>
          {' '}{decision.consequence} {evidence(decision.evidence)}</p>)}
      </article>)}
      {content.draft.decisions.map(decision => <p key={decision.id}>
        <strong>{decision.question}</strong> {decision.consequence} {evidence(decision.evidence)}
      </p>)}
      {content.draft.assumptions.length > 0 && <details><summary>Assumptions</summary>
        <ul>{content.draft.assumptions.map(item => <li key={item}>{item}</li>)}</ul>
      </details>}
    </>}
    {section === 'Tasks' && selected.map(strategy => {
      const order = content.order[strategy.id] ?? []
      const tasks = [...strategy.tasks].sort((a, b) =>
        (order.indexOf(a.id) + 1 || Infinity) - (order.indexOf(b.id) + 1 || Infinity))
      return <article className="plan-section" key={strategy.id}>
        <h3>{strategy.title}</h3>
        <ol>{tasks.map(task => <li key={task.id}>
          <strong>{task.title}</strong> <span className="note">· {task.phase}</span>
          {task.prerequisites.length > 0 && <ul>{task.prerequisites.map((dependency, i) =>
            <li key={`${dependency.task}-${i}`}>{dependency.kind} · {tasks.find(item => item.id === dependency.task)?.title ?? dependency.task} · {dependency.reason}</li>)}</ul>}
          {task.requires.length + task.effects.length > 0 && <details><summary>Preconditions and expected effects</summary>
            <pre className="plan-code">{JSON.stringify({ requires: task.requires, effects: task.effects }, null, 2)}</pre>
          </details>}
          {task.verification?.length ? <ul>{task.verification.map(item =>
            <li key={item.obligation}>Verify {item.target} · {item.property} · {item.scope}
              <p>Input {item.input}</p><p>Expected {item.expected}</p>
            </li>)}</ul> : null}
        </li>)}</ol>
      </article>
    })}
    {section === 'Verification' && <><p className="note">Verification obligations describe future checks.</p><ul className="plan-obligations">
      {[...content.obligations].sort((a, b) => Number(b.critical) - Number(a.critical)).map(item =>
        <li key={item.id}><strong>{item.target} · {item.property}</strong>
          <span className="note"> · {item.origin.replaceAll('_', ' ')} · {item.status}{item.critical ? ' · critical' : ''}</span>
          <p>{item.setup} {item.assertion}</p>
          {item.reason && <p className="note">{item.reason.replaceAll('_', ' ').toLowerCase()}</p>}
          {item.consequences?.length ? <ul>{item.consequences.map(consequence =>
            <li key={consequence}>{consequence}</li>)}</ul> : null}
          {item.test_signals.length > 0 && <details><summary>Static test signals</summary>
            <pre className="plan-code">{JSON.stringify(item.test_signals, null, 2)}</pre>
          </details>}
          {evidence(item.evidence)}
        </li>)}
    </ul></>}
    {section === 'Findings' && <>
      <ul>{content.checks.map((item, i) => <li key={`${item.code}-${i}`}>
        <strong>{item.status.replaceAll('_', ' ')}</strong> · {item.code.replaceAll('_', ' ').toLowerCase()}
        {item.subjects.length > 0 ? ` · ${item.subjects.join(', ')}` : ''} {evidence(item.evidence)}
      </li>)}</ul>
      <ul>{content.assertions.map(item => <li key={item.id}>
        <strong>{item.text.startsWith('Review conditional investigation:') ? 'Imported hypothesis' : item.origin === 'developer' ? 'Recorded intent' : item.origin === 'producer' ? 'Producer observation' : item.classification}</strong> · {item.origin} · {item.text} {evidence(item.evidence)}
      </li>)}</ul>
      {content.analysis.map(item => <details key={item.receipt}>
        <summary>{item.tool.replaceAll('_', ' ')}{item.mode ? ` · ${item.mode}` : ''}</summary>
        {item.report_digest && <p><code>{item.report_digest}</code></p>}
        {evidence(item.evidence_ids)}
        <pre className="plan-code">{JSON.stringify(
          item.findings ?? item.rules ?? item.relationships, null, 2,
        )}</pre>
      </details>)}
      {content.gaps.length > 0 && <details><summary>Evidence limitations ({content.gaps.length})</summary>
        <ul>{content.gaps.map(item => <li key={item}>{item.replaceAll('_', ' ').toLowerCase()}</li>)}</ul>
      </details>}
    </>}
  </section>
}
