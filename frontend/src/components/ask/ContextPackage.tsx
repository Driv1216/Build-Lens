import type { ContextResponse } from '../../api/embeddings'
import { SourceLines } from '../../ui'
import { Disclosure } from '../evidence/Codes'
import { lineRange, plural, words } from '../evidence/format'
import { visible } from '../evidence/visible'
import { RERANKER, decisionReason } from './retrieval'

export function ContextPackage({ value }: { value: ContextResponse }) {
  const excluded = value.decisions.filter(item => item.disposition === 'excluded')
  return <div className="stack">
    <p>{plural(value.item_count, 'part')}, {value.budget.used.toLocaleString()} of {plural(value.budget.limit, 'byte')}. {RERANKER[value.reranker_state] ?? words(value.reranker_state)}</p>
    {value.items.length ? <ol className="hits">{value.items.map((item, index) => <li key={`${item.chunk_id}:${item.part_index}`}>
      <p><code>{visible(item.locator)}</code> <span className="muted">{lineRange(item.span.start_line, item.span.end_line)}</span></p>
      <p className="statement-meta"><span>{item.selected_as_seed ? 'Matched the words' : 'Added as neighbouring code'}</span>
        {item.retrieval ? <span>Search rank {item.retrieval.rank}</span> : null}{item.rerank_rank ? <span>Ranking model rank {item.rerank_rank}</span> : null}<span>{plural(item.context_cost, 'byte')}</span></p>
      <SourceLines text={visible(item.content)} start={item.span.start_line} label={`Part ${index + 1} to send, ${item.locator}`} />
    </li>)}</ol> : <p>No part qualified, so Ask would answer that there is not enough evidence.</p>}
    <Disclosure label={`Left out (${excluded.length})`}>{excluded.length ? <ul>{excluded.map((item, index) => <li key={index}><code>{visible(item.locator)}</code> {decisionReason(item.reason)}</li>)}</ul> : <p className="muted">Nothing was left out.</p>}</Disclosure>
  </div>
}
