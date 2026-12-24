import { useState, type ReactNode } from 'react'
import type { ImpactChange, ImpactFinding, ImpactStep, ImpactWitness } from '../../api/impact'
import { Button, MarginRow, Panel, TierMark } from '../../ui'
import { Cite } from '../evidence/Cite'
import { Disclosure } from '../evidence/Codes'
import { codeSentence } from '../evidence/codeText'
import { Exhibit } from '../evidence/Exhibit'
import { plural } from '../evidence/format'
import { TIER_BASIS } from '../evidence/tiers'
import { useExhibit } from '../evidence/useExhibit'
import { visible } from '../evidence/visible'
import { consequenceText, mechanismText, PRIORITIES, priorityOf, propertyText, subjectName } from './words'

const PAGE = 30
const witnesses = (finding: ImpactFinding): ImpactWitness[] => finding.witnesses ?? (finding.witness ? [finding.witness] : [])
const lineOf = (witness: ImpactWitness | undefined): number | null =>
  witness?.local?.line ?? witness?.line ?? witness?.new_line ?? witness?.old_line ?? null

function place(finding: ImpactFinding): { locator: string; line: number | null } | null {
  const first = witnesses(finding)[0]
  const locator = first?.local?.locator ?? finding.locator ?? first?.steps?.at(-1)?.locator
  return locator ? { locator, line: lineOf(first) } : null
}

/** Findings in the order they deserve attention. The letter in the address is the report's own order. */
export function Findings({ findings, changes, freshness }: { findings: ImpactFinding[]; changes: ImpactChange[]; freshness?: ReactNode }) {
  const { open, show, close } = useExhibit()
  const numbered = PRIORITIES.map(group => ({ ...group, items: findings.map((finding, index) => ({ finding, key: `F${index + 1}`, number: index + 1 })).filter(item => priorityOf(item.finding) === group.id) }))
  const selected = numbered.flatMap(group => group.items).find(item => item.key === open)
  return <>
    {numbered.filter(group => group.items.length).map(group => <Group key={group.id} title={group.title} note={group.note} items={group.items} open={open} onOpen={show} />)}
    {selected ? <FindingExhibit finding={selected.finding} number={selected.number} change={changes.find(item => item.id === selected.finding.origin)} freshness={freshness} onClose={close} /> : null}
  </>
}

type Numbered = { finding: ImpactFinding; key: string; number: number }

function Group({ title, note, items, open, onOpen }: { title: string; note: string; items: Numbered[]; open: string | null; onOpen: (key: string) => void }) {
  const [limit, setLimit] = useState(PAGE)
  return <Panel title={title}>
    <p className="muted">{note}</p>
    <ul className="statements">{items.slice(0, limit).map(({ finding, key, number }) => {
      const at = place(finding)
      return <MarginRow key={key} as="li" margin={<TierMark tier={finding.relationship_tier} />}>
        <div className="statement-line"><p><strong>{visible(subjectName(finding))}</strong></p>
          <Cite number={number} target={{ locator: at?.locator ?? finding.entity, start: at?.line, end: at?.line }} open={open === key} onOpen={() => onOpen(key)} /></div>
        <p>{consequenceText(finding.consequence)}.</p>
        <p className="statement-meta"><span>{mechanismText(finding.mechanism)}</span><span>{finding.distance === 'direct' ? 'directly connected' : 'through other code'}</span>
          {finding.side ? <span>{finding.side === 'old' ? 'before the change' : 'after the change'}</span> : null}{at ? <span>{visible(at.locator)}{at.line ? `, line ${at.line}` : ''}</span> : null}</p>
      </MarginRow>
    })}</ul>
    {items.length > limit ? <div className="row"><Button onClick={() => setLimit(limit + PAGE)}>Show more</Button><span className="muted">{limit} of {items.length} shown</span></div> : null}
  </Panel>
}

function FindingExhibit({ finding, number, change, freshness, onClose }: { finding: ImpactFinding; number: number; change?: ImpactChange; freshness?: ReactNode; onClose: () => void }) {
  const paths = witnesses(finding)
  const at = place(finding)
  const gaps = [...new Set([...(finding.uncertainty ?? []), ...paths.flatMap(path => path.conditions ?? [])])]
  return <Exhibit id={`F${number}`} title={`Exhibit ${number}`} tier={finding.relationship_tier} basis={TIER_BASIS[finding.relationship_tier]} gaps={gaps} onClose={onClose}
    freshness={freshness}
    statement={<><p><strong>{visible(subjectName(finding))}</strong></p><p>{consequenceText(finding.consequence)}.</p></>}
    source={at ? { locator: at.locator, start: at.line, missing: 'A report records where the evidence is, not its text.' } : null}>
    {change ? <section className="exhibit-part"><h3>The change it follows from</h3><p>{visible(change.entity ?? change.locator)}{change.field ? <>, <code>{visible(change.field)}</code></> : null}: {propertyText(change.property)}</p></section> : null}
    {finding.priority?.reasons.length ? <section className="exhibit-part"><h3>Why it is listed here</h3><ul>{finding.priority.reasons.map(reason => <li key={reason}>{codeSentence(reason)}</li>)}</ul></section> : null}
    {paths.some(path => path.steps?.length) ? <section className="exhibit-part"><h3>How it is connected</h3>
      {paths.filter(path => path.steps?.length).map((path, index) => <Path key={index} steps={path.steps!} title={paths.length > 1 ? `Path ${index + 1}, ${plural(path.steps!.length, 'step')}` : null} />)}</section> : null}
    <Disclosure label="Recorded evidence"><pre className="impact-record" tabIndex={0} role="region" aria-label={`Recorded evidence of exhibit ${number}`}>{visible(JSON.stringify(paths, null, 2))}</pre></Disclosure>
  </Exhibit>
}

function Path({ steps, title }: { steps: ImpactStep[]; title: string | null }) {
  return <div className="stack-tight">{title ? <p className="muted">{title}</p> : null}
    <ol className="impact-path">{steps.map((step, index) => <li key={`${step.key}:${index}`}>
      <p><code>{visible(step.source)}</code> {step.relation.replaceAll('_', ' ')} <code>{visible(step.target)}</code></p>
      <p className="statement-meta"><TierMark tier={step.tier} />{step.locator ? <span>{visible(step.locator)}</span> : null}</p></li>)}</ol></div>
}
