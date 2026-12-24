import type { ReactNode } from 'react'
import type { Hypothesis, Investigation } from '../../api/investigations'
import { MarginRow, Panel, StatusWord } from '../../ui'
import { Cite } from '../evidence/Cite'
import { CodeList, Disclosure } from '../evidence/Codes'
import { codeSentence } from '../evidence/codeText'
import { sentence } from '../evidence/format'
import { ModelText } from '../evidence/ModelText'
import { useExhibit } from '../evidence/useExhibit'
import { visible } from '../evidence/visible'
import { FoundExhibit } from './FoundExhibit'
import { AUTHOR, DISPOSITION, STANDING, TOOLS } from './words'

type Cites = (ids: string[]) => ReactNode

export function Findings({ state }: { state: Investigation }) {
  const { open, show, close } = useExhibit()
  const numbers = new Map(state.evidence.map((item, index) => [item.id, index + 1]))
  const cites: Cites = ids => {
    const known = [...new Set(ids)].flatMap(id => numbers.has(id) ? [state.evidence[numbers.get(id)! - 1]] : [])
    return known.length ? <span className="cites">{known.slice(0, 12).map(item => <Cite key={item.id} number={numbers.get(item.id)!} open={open === item.id} onOpen={() => show(item.id)}
      target={{ locator: item.handle.locator ?? TOOLS[item.tool] ?? item.tool, start: item.handle.line, end: item.handle.line }} />)}{known.length > 12 ? <span className="muted"> and {known.length - 12} more</span> : null}</span> : null
  }
  const selected = state.evidence.find(item => item.id === open)
  return <>
    <Panel title="Possible explanations">
      {state.hypotheses.length ? <ul className="statements">{state.hypotheses.map(card => <li key={card.id} className="investigate-card"><Card card={card} cites={cites} /></li>)}</ul>
        : <p>{state.status === 'completed' ? 'No explanation could be tied to the source. That does not show that the code is right.' : 'Nothing found so far points to an explanation.'}</p>}
    </Panel>
    <Panel title="What it looked for">
      {state.questions.length ? <ul className="statements">{state.questions.map(item => {
        const standing = DISPOSITION[item.disposition] ?? { tone: 'none' as const, text: sentence(item.disposition) }
        return <MarginRow key={item.id} as="li" margin={<StatusWord tone={standing.tone}>{standing.text}</StatusWord>}><p>{visible(item.text)}</p>{cites(item.evidence)}<CodeList codes={item.limits} /></MarginRow>
      })}</ul> : <p className="muted">It has not chosen its questions yet.</p>}
    </Panel>
    {state.runtime_proposals?.length ? <Panel title="Suggested runs"><p>A model suggests these runs. None was made. Each needs a Build and its own approval.</p>
      <ModelText><pre className="investigate-record" tabIndex={0} role="region" aria-label="Suggested runs">{visible(JSON.stringify(state.runtime_proposals, null, 2))}</pre></ModelText></Panel> : null}
    <Panel title={`Evidence (${state.evidence.length})`}>
      {state.evidence.length ? <ul className="statements investigate-evidence">{state.evidence.map(item => <li key={item.id}><div className="statement-line">
        <p>{item.handle.locator ? <code>{visible(item.handle.locator)}</code> : TOOLS[item.tool] ?? sentence(item.tool)}{item.handle.line ? <span className="muted"> line {item.handle.line}</span> : null}{item.handle.locator ? <span className="muted"> {TOOLS[item.tool] ?? sentence(item.tool)}</span> : null}</p>{cites([item.id])}</div></li>)}</ul>
        : <p className="muted">No evidence has been collected.</p>}
    </Panel>
    {selected ? <FoundExhibit key={selected.id} run={state.id} evidence={selected} number={numbers.get(selected.id)!} snapshot={state.intent.snapshot_id} onClose={close} /> : null}
  </>
}

function Card({ card, cites }: { card: Hypothesis; cites: Cites }) {
  const { interpretation } = card
  const standing = STANDING[interpretation.status] ?? { tone: 'none' as const, text: sentence(interpretation.status) }
  const rules = (outcome: string) => card.mechanical.filter(item => item.outcome === outcome)
  const [holds, refuted, undecided] = [rules('established'), rules('refuted'), rules('undetermined')]
  const model = interpretation.attributed_to === 'model'
  const reading = <><p>{visible(interpretation.text)}</p>{interpretation.alternatives.length ? <section className="stack-tight"><h4>It could also be</h4><ul>{interpretation.alternatives.map(item => <li key={item}>{visible(codeSentence(item))}</li>)}</ul></section> : null}</>
  return <>
    <div className="statement-line"><h3>{visible(card.prediction)}</h3><StatusWord tone={standing.tone}>{standing.text}</StatusWord></div>
    <div className="for-against">
      <section className="support"><h4>For it</h4>{holds.length ? <Rules items={holds} cites={cites} /> : null}{cites(interpretation.premises)}{holds.length || interpretation.premises.length ? null : <p className="muted">Nothing was recorded.</p>}</section>
      <section className="against"><h4>Against it</h4>{refuted.length ? <Rules items={refuted} cites={cites} /> : null}{cites(interpretation.counterevidence)}{refuted.length || interpretation.counterevidence.length ? null : <p className="muted">Nothing was recorded. That does not show that nothing exists.</p>}</section>
    </div>
    {undecided.length ? <section className="stack-tight"><h4>Could not be decided</h4><Rules items={undecided} cites={cites} /></section> : null}
    {model ? <ModelText>{reading}</ModelText> : <div className="stack-tight"><p className="statement-meta">{AUTHOR[interpretation.attributed_to] ?? sentence(interpretation.attributed_to)}</p>{reading}</div>}
    <p><strong>What would settle it:</strong> {visible(codeSentence(card.refuter_or_gap))}</p>
  </>
}

function Rules({ items, cites }: { items: Hypothesis['mechanical']; cites: Cites }) {
  return <ul className="investigate-rules">{items.map((item, index) => <li key={index}>
    <p><code>{visible(item.proposition.subject)}</code>, {visible(item.proposition.property.replaceAll('_', ' '))} {cites(item.witnesses)}</p>
    {item.proposition.condition.length ? <p className="muted">Holds {item.proposition.condition.map(value => visible(codeSentence(value)).replace(/\.$/, '')).join('; ')}.</p> : null}
    {item.limits.length ? <Disclosure label="Its limits"><CodeList codes={item.limits} /></Disclosure> : null}</li>)}</ul>
}
