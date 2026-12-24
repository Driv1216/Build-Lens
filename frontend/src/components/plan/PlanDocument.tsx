import type { ReactNode } from 'react'
import { Link } from 'react-router'
import type { Assertion, PlanContent, Strategy } from '../../api/planning'
import { MarginRow, StatusWord, Tabs } from '../../ui'
import { Cite } from '../evidence/Cite'
import { CodeList, Disclosure } from '../evidence/Codes'
import { codeSentence } from '../evidence/codeText'
import { plural, sentence } from '../evidence/format'
import { ModelText } from '../evidence/ModelText'
import { useExhibit } from '../evidence/useExhibit'
import { useLink } from '../evidence/useLink'
import { visible } from '../evidence/visible'
import { EvidenceRecord, PlanExhibit } from './PlanExhibit'
import { ASSESSMENT, author, familyText, OBLIGATION, PHASES } from './planWords'

/** What a plan says, with every statement next to the evidence it names. */
export function PlanDocument({ content, freshness }: { content: PlanContent; freshness?: ReactNode }) {
  const { open, show, close } = useExhibit()
  const numbers = new Map(content.evidence.map((item, index) => [item.id, index + 1]))
  const cites = (ids: string[]) => {
    const known = ids.flatMap(id => numbers.has(id) ? [content.evidence[numbers.get(id)! - 1]] : [])
    return known.length ? <span className="cites">{known.slice(0, 8).map(item => <Cite key={item.id} number={numbers.get(item.id)!} target={{ locator: item.locator ?? sentence(item.kind).toLowerCase(), start: item.line, end: item.line }}
      open={open === item.id} onOpen={() => show(item.id)} />)}{known.length > 8 ? <span className="muted"> and {known.length - 8} more</span> : null}</span> : null
  }
  const strategies = [...content.draft.strategies].sort((a, b) => Number(b.id === content.draft.recommended) - Number(a.id === content.draft.recommended))
  const wanted = [...content.intent.requirements, ...content.intent.constraints]
  const selected = content.evidence.find(item => item.id === open)
  const view = { content, strategies, cites }
  return <>
    {wanted.length ? <Disclosure label={`What you asked for (${wanted.length})`} open={!strategies.length}><ul>{wanted.map(item =>
      <li key={item.id}>{visible(item.text)} <span className="muted">{item.family === 'other' ? '' : `${familyText(item.family)}, `}{item.hard ? 'required' : 'preferred'}</span></li>)}</ul></Disclosure> : null}
    <Tabs label="Parts of the plan" param="part" tabs={[
      { id: 'strategy', label: 'Strategy', content: () => <Strategies {...view} /> },
      { id: 'tasks', label: 'Tasks', content: () => <Tasks {...view} /> },
      { id: 'checks', label: 'What to test', content: () => <Obligations {...view} /> },
      { id: 'findings', label: 'Findings', content: () => <Findings {...view} /> },
      { id: 'evidence', label: `Evidence (${content.evidence.length})`, content: () => <EvidenceRecord content={content} open={open} onOpen={show} /> },
    ]} />
    {selected ? <PlanExhibit key={selected.id} evidence={selected} number={numbers.get(selected.id)!} content={content} freshness={freshness} onClose={close} /> : null}
  </>
}

type View = { content: PlanContent; strategies: Strategy[]; cites: (ids: string[]) => ReactNode }

/** The words of a draft are model text, or were supplied by hand. Neither is evidence. */
function Draft({ content, children }: { content: PlanContent; children: ReactNode }) {
  const model = author(content)
  return model ? <ModelText source={visible(model)}>{children}</ModelText>
    : <div className="stack"><p className="muted">This draft was supplied, not written by a model here. Its form and references were checked, not its claims.</p>{children}</div>
}

function Nothing({ what }: { what: string }) { return <p className="muted">There is no strategy yet, so there {what}.</p> }

function Strategies({ content, strategies, cites }: View) {
  if (!strategies.length) return <Nothing what="is nothing to compare" />
  return <Draft content={content}>
    {strategies.map(strategy => {
      const standing = ASSESSMENT[content.assessments?.find(item => item.strategy === strategy.id)?.status ?? '']
      return <section key={strategy.id} className="plan-strategy" aria-label={strategy.title}>
        <div className="statement-line"><h3>{visible(strategy.title)}</h3>{standing ? <StatusWord tone={standing.tone}>{standing.text}</StatusWord> : null}</div>
        {strategy.id === content.draft.recommended ? <p className="muted">Recommended in the draft. The choice is yours.</p> : null}
        <p>{visible(strategy.rationale)}</p>
        {strategy.tradeoffs.length ? <section><h4>What it costs</h4><ul>{strategy.tradeoffs.map(item => <li key={item}>{visible(item)}</li>)}</ul></section> : null}
        {strategy.changes.length ? <section><h4>Changes</h4><ul className="statements">{strategy.changes.map(item => <li key={item.id} className="plan-row">
          <div className="statement-line"><code>{visible(item.target)}</code>{cites(item.evidence)}</div><p>{visible(item.description)}</p></li>)}</ul></section> : null}
        {strategy.risks.length ? <section><h4>Risks</h4><ul className="statements">{strategy.risks.map(item => <li key={item.title} className="plan-row">
          <div className="statement-line"><p><strong>{visible(item.title)}</strong> <span className="muted">{item.severity}</span></p>{cites(item.evidence)}</div>
          <p>{visible(item.consequence)}</p>{item.uncertainty ? <p className="muted">Not certain: {visible(item.uncertainty)}</p> : null}</li>)}</ul></section> : null}
        <Decisions items={strategy.decisions} cites={cites} />
      </section>
    })}
    {content.draft.decisions.length ? <section className="plan-strategy"><h3>For the whole plan</h3><Decisions items={content.draft.decisions} cites={cites} /></section> : null}
    {content.draft.assumptions.length ? <section className="plan-strategy"><h3>Taken for granted</h3><ul>{content.draft.assumptions.map(item => <li key={item}>{visible(item)}</li>)}</ul></section> : null}
  </Draft>
}

function Decisions({ items, cites }: { items: Strategy['decisions']; cites: View['cites'] }) {
  if (!items.length) return null
  return <section><h4>Decisions for you</h4><ul className="statements">{items.map(item => <li key={item.id} className="plan-row">
    <div className="statement-line"><p><strong>{visible(item.question)}</strong></p>{cites(item.evidence)}</div><p>{visible(item.consequence)}</p></li>)}</ul></section>
}

function Tasks({ content, strategies }: View) {
  if (!strategies.length) return <Nothing what="are no tasks" />
  return <Draft content={content}>{strategies.map(strategy => {
    const order = content.order[strategy.id] ?? []
    const place = (id: string) => order.indexOf(id) + 1 || Infinity
    const tasks = [...strategy.tasks].sort((a, b) => place(a.id) - place(b.id))
    const names = new Map(tasks.map((item, index) => [item.id, index + 1]))
    return <section key={strategy.id} className="plan-strategy" aria-label={`Tasks of ${strategy.title}`}><h3>{visible(strategy.title)}</h3>
      {!tasks.length ? <p className="muted">This strategy has no tasks.</p> : null}
      {order.length < tasks.length ? <p><StatusWord tone="warn">Some tasks have no valid order</StatusWord> They come last.</p> : null}
      <ol className="plan-tasks">{tasks.map(task => <li key={task.id}>
        <p><strong>{visible(task.title)}</strong> <span className="muted">{PHASES[task.phase] ?? task.phase}</span></p>
        {task.prerequisites.length ? <ul>{task.prerequisites.map((item, index) => <li key={`${item.task}-${index}`}>After {names.has(item.task) ? `task ${names.get(item.task)}` : <code>{visible(item.task)}</code>}: {visible(item.reason)}</li>)}</ul> : null}
        {task.verification?.length ? <Disclosure label={plural(task.verification.length, 'test')}><ul>{task.verification.map(item =>
          <li key={item.obligation}><p><strong>{visible(item.target)}</strong>, {item.property.replaceAll('_', ' ')}</p><p>Given {visible(item.input)}</p><p>Expect {visible(item.expected)}</p></li>)}</ul></Disclosure> : null}
        {task.requires.length + task.effects.length ? <Disclosure label="Needed before and true afterwards"><pre className="plan-record" tabIndex={0} role="region" aria-label={`Conditions of ${task.title}`}>{visible(JSON.stringify({ requires: task.requires, effects: task.effects }, null, 2))}</pre></Disclosure> : null}
      </li>)}</ol></section>
  })}</Draft>
}

function Obligations({ content, cites }: View) {
  const items = [...content.obligations].sort((a, b) => Number(b.critical) - Number(a.critical))
  if (!items.length) return <p className="muted">Nothing to test was worked out yet.</p>
  return <div className="stack"><p className="muted">These are tests to make later. None of them was run.</p>
    <ul className="statements">{items.map(item => {
      const status = OBLIGATION[item.status] ?? { tone: 'warn' as const, text: sentence(item.status) }
      return <MarginRow key={item.id} as="li" margin={<StatusWord tone={status.tone}>{status.text}</StatusWord>}>
        <div className="statement-line"><p><strong>{visible(item.target)}</strong>, {visible(item.property.replaceAll('_', ' '))}</p>{cites(item.evidence)}</div>
        <p>{visible(item.setup)} {visible(item.assertion)}</p>
        <p className="statement-meta"><span>{item.critical ? 'Critical' : 'Not critical'}</span><span>{item.origin === 'model_proposed' ? 'Proposed in the draft' : 'Worked out from the evidence and the draft'}</span></p>
        {item.reason ? <p className="muted">{codeSentence(item.reason)}</p> : null}
        {item.consequences?.length ? <ul>{item.consequences.map(text => <li key={text}>{visible(text)}</li>)}</ul> : null}
        {item.test_signals.length ? <Disclosure label={plural(item.test_signals.length, 'existing test that may help', 'existing tests that may help')}><pre className="plan-record" tabIndex={0} role="region" aria-label={`Existing tests for ${item.target}`}>{visible(JSON.stringify(item.test_signals, null, 2))}</pre></Disclosure> : null}
      </MarginRow>
    })}</ul></div>
}

const VERDICTS = [
  { id: 'supported_violation', title: 'Problems found', className: 'against' }, { id: 'undetermined', title: 'Could not be decided', className: '' }, { id: 'supported_satisfaction', title: 'Holds', className: 'support' },
]

function Findings({ content, cites }: View) {
  const link = useLink()
  const names = new Map(content.draft.strategies.map(item => [item.id, item.title]))
  return <div className="stack">
    {content.checks.length ? <div className="for-against">{VERDICTS.map(({ id, title, className }) => {
      const items = content.checks.filter(item => item.status === id)
      return <section key={id} className={items.length ? className : undefined}><h3>{title} ({items.length})</h3>
        {items.length ? <ul className="statements">{items.map((item, index) => <li key={`${item.code}-${index}`} className="plan-row"><div className="statement-line"><p>{codeSentence(item.code)}</p>{cites(item.evidence)}</div>
          {item.strategy || item.subjects.length ? <p className="statement-meta">{item.strategy ? <span>{visible(names.get(item.strategy) ?? item.strategy)}</span> : null}{item.subjects.length ? <span>{visible(item.subjects.slice(0, 6).join(', '))}{item.subjects.length > 6 ? ` and ${item.subjects.length - 6} more` : ''}</span> : null}</p> : null}</li>)}</ul>
          : <p className="muted">None.</p>}</section>
    })}</div> : <p className="muted">No check has run, because there is no strategy yet.</p>}
    <Assertions items={content.assertions} cites={cites} model={author(content)} />
    {content.analysis.length ? <section className="stack-tight"><h3>Analyses</h3>{content.analysis.map((item, index) => <Disclosure key={item.receipt ?? index} label={`${sentence(item.tool)}${item.mode ? `, ${item.mode}` : ''}`}>
      {item.report_digest && item.tool === 'analyze_impact' ? <p><Link to={link('impact', { report: item.report_digest })}>Open the impact report</Link></p> : null}
      {cites(item.evidence_ids ?? [])}<CodeList codes={item.gaps ?? []} />
      <pre className="plan-record" tabIndex={0} role="region" aria-label={`Record of ${item.tool.replaceAll('_', ' ')} ${index + 1}`}>{visible(JSON.stringify(item.findings ?? item.rules ?? item.relationships ?? item.facts ?? [], null, 2))}</pre></Disclosure>)}</section> : null}
  </div>
}

const FROM_INVESTIGATION = 'Review conditional investigation:'

function Assertions({ items, cites, model }: { items: Assertion[]; cites: View['cites']; model: string | null }) {
  const imported = items.filter(item => item.text.startsWith(FROM_INVESTIGATION))
  const said = items.filter(item => !imported.includes(item) && item.origin === 'model')
  const recorded = items.filter(item => item.origin === 'producer')
  const rows = (list: Assertion[]) => <ul className="statements">{list.map(item => <li key={item.id} className="plan-row"><div className="statement-line"><p>{visible(item.text)}</p>{cites(item.evidence)}</div>
    {item.origin === 'model' ? <p className="statement-meta"><span>{item.classification === 'unknown' ? 'Rests on nothing that was found' : 'Inferred from the evidence it names'}</span></p> : null}</li>)}</ul>
  return <>
    {said.length ? <section className="stack-tight"><h3>Claims of the draft</h3>{model ? <ModelText source={visible(model)}>{rows(said)}</ModelText> : rows(said)}</section> : null}
    {imported.length ? <section className="stack-tight"><h3>Questions from an investigation</h3>{rows(imported)}</section> : null}
    {recorded.length ? <Disclosure label={`Recorded by the tools (${recorded.length})`}>{rows(recorded)}</Disclosure> : null}
  </>
}
