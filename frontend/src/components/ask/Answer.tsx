import { Link } from 'react-router'
import type { AskEvidence, AskResponse } from '../../api/ask'
import { Panel, StatusWord } from '../../ui'
import { Cite } from '../evidence/Cite'
import { Disclosure } from '../evidence/Codes'
import { lineRange, measured, plural } from '../evidence/format'
import { ModelText } from '../evidence/ModelText'
import { useExhibit } from '../evidence/useExhibit'
import { useLink } from '../evidence/useLink'
import { visible } from '../evidence/visible'
import { PartExhibit } from './PartExhibit'
import { MODES, RERANKER } from './retrieval'

/** Evidence numbered by first use in the answer, then the parts that were sent and not cited. */
function numberEvidence(result: AskResponse): { source: AskEvidence; number: number; cited: boolean }[] {
  const order = [...new Set(result.answer.statements.flatMap(statement => statement.evidence_ids))]
  const known = new Map(result.evidence.map(source => [source.evidence_id, source]))
  const cited = order.flatMap(id => known.has(id) ? [known.get(id)!] : [])
  const rest = result.evidence.filter(source => !order.includes(source.evidence_id))
  return [...cited, ...rest].map((source, index) => ({ source, number: index + 1, cited: index < cited.length }))
}

export function Answer({ result, question, replaced }: { result: AskResponse; question?: string; replaced: boolean }) {
  const { open, show, close } = useExhibit()
  const link = useLink()
  const numbered = numberEvidence(result)
  const byId = new Map(numbered.map(item => [item.source.evidence_id, item]))
  const selected = numbered.find(item => `ask:${item.source.evidence_id}` === open)
  const uncited = numbered.filter(item => !item.cited)
  const cite = (item: (typeof numbered)[number]) => <Cite key={item.source.evidence_id} number={item.number}
    target={{ locator: item.source.item.locator, start: item.source.item.span.start_line, end: item.source.item.span.end_line }}
    open={selected === item} onOpen={() => show(`ask:${item.source.evidence_id}`)} />
  return <Panel title={result.status === 'answered' ? 'Answer' : 'Not enough evidence to answer'}>
    <div className="stack" aria-live="polite">
      {question ? <p className="asked">{visible(question)}</p> : null}
      {replaced ? <div className="notice notice-warn"><p className="notice-title">The evidence has changed since this answer.</p><p>Content or embeddings were rebuilt. Ask again to use what is current.</p></div> : null}
      {result.status === 'answered' ? <ModelText source={result.returned_model ?? String(result.model_contract.model_id ?? 'model not recorded')}>
        <ol className="answer">{result.answer.statements.map((statement, index) => <li key={index}>
          <p>{visible(statement.text)} <span className="cites">{statement.evidence_ids.flatMap(id => byId.has(id) ? [cite(byId.get(id)!)] : [])}</span></p>
          {statement.support === 'inference' ? <p className="statement-meta"><StatusWord tone="warn">The model marks this as its own inference</StatusWord></p> : null}
        </li>)}</ol>
      </ModelText> : <p>{visible(result.answer.text)}</p>}
      {result.status === 'answered' ? <p className="muted">A citation shows which source the model was given. It does not prove the statement, and contradicting code is not searched for here. <Link to={link('claims')}>Check a claim</Link></p> : null}
      {uncited.length ? <Disclosure label={`Sent to the model but not cited (${uncited.length})`}>
        <ul className="part-list">{uncited.map(item => <li key={item.source.evidence_id}>{cite(item)} <code>{visible(item.source.item.locator)}</code> <span className="muted">{lineRange(item.source.item.span.start_line, item.source.item.span.end_line)}</span></li>)}</ul>
      </Disclosure> : null}
      <Disclosure label="How this answer was made"><Provenance result={result} /></Disclosure>
    </div>
    {selected ? <PartExhibit id={`ask:${selected.source.evidence_id}`} number={selected.number} part={selected.source.item}
      basis={selected.cited ? 'This stored source was given to the model, and the answer cites it.' : 'This stored source was given to the model. The answer does not cite it.'}
      statement={selected.cited ? <ModelText>{result.answer.statements.filter(item => item.evidence_ids.includes(selected.source.evidence_id)).map((item, index) => <p key={index}>{visible(item.text)}</p>)}</ModelText> : undefined}
      reasons={replaced ? ['PROCESSING_AUTHORITY_CHANGED'] : []} onClose={close} /> : null}
  </Panel>
}

function Provenance({ result }: { result: AskResponse }) {
  const { context } = result
  return <dl className="record">
    <dt>Search</dt><dd>{MODES[context.retrieval.executed_mode].label}{context.retrieval.executed_mode !== context.retrieval.requested_mode ? `, instead of ${MODES[context.retrieval.requested_mode].label.toLowerCase()}` : ''}. {plural(context.retrieval.candidate_count, 'candidate')}{context.retrieval.candidates_truncated ? ', and more were cut off' : ''}.</dd>
    <dt>Order</dt><dd>{RERANKER[context.reranker_state] ?? context.reranker_state}</dd>
    <dt>Evidence sent</dt><dd>{plural(result.evidence.length, 'part')}, {plural(context.budget.used, 'byte')}. {result.generation_decisions.length ? `${plural(result.generation_decisions.filter(item => item.disposition === 'excluded').length, 'part')} left out.` : ''}</dd>
    <dt>Model</dt><dd>{String(result.model_contract.provider ?? 'provider not recorded')}, {result.returned_model ?? 'no model answered'}</dd>
    <dt>Tokens</dt><dd>{result.usage_input_tokens === null ? 'input not measured' : `${measured(result.usage_input_tokens)} in`}, {result.usage_output_tokens === null ? 'output not measured' : `${measured(result.usage_output_tokens)} out`}</dd>
    <dt>Time</dt><dd>{measured(result.total_seconds, 1, ' seconds')}</dd>
    <dt>Rules</dt><dd><code>{String(result.generation_policy.version ?? 'not recorded')}</code> <code>{result.prompt_version}</code></dd>
  </dl>
}
