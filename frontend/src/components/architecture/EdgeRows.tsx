import type { ReactNode } from 'react'
import type { ArchEdge, Gaps as GapData } from '../../api/architecture'
import { MarginRow, StatusWord, TierMark } from '../../ui'
import { CodeList, Disclosure } from '../evidence/Codes'
import { codeSentence } from '../evidence/codeText'
import { plural, sentence } from '../evidence/format'
import { visible } from '../evidence/visible'
import { useSelection } from './useScope'
import { classWord, edgeItem, label, RESOLUTION, verb, type Item } from './words'

export function NodeButton({ id, children }: { id: string; children?: ReactNode }) {
  const { select } = useSelection()
  return <button type="button" className="text-button" onClick={() => select(id)}>{children ?? label(id)}</button>
}

/** One relation. An unresolved target stays visible, with the reason. */
export function EdgeRow({ edge, cite, side }: { edge: ArchEdge; cite: (item: Item) => ReactNode; side: 'out' | 'in' | 'both' }) {
  const target = edge.target_key ? <NodeButton id={edge.target_key} /> : <code>{visible(edge.target_text ?? 'unknown')}</code>
  const status = edge.resolution_status
  return <MarginRow as="li" margin={<TierMark tier={edge.tier} />}>
    <div className="statement-line"><p>
      {side === 'out' ? <>{sentence(verb(edge.kind))} {target}</> : side === 'in' ? <><NodeButton id={edge.source_key} /> {verb(edge.kind)} this</> : <><NodeButton id={edge.source_key} /> {verb(edge.kind)} {target}</>}
    </p>{cite(edgeItem(edge))}</div>
    <p className="statement-meta">
      {status && !['resolved', 'external'].includes(status) ? <StatusWord tone="warn">{RESOLUTION[status] ?? sentence(status)}</StatusWord> : null}
      {status === 'external' ? <span>Outside this repository</span> : null}
      {edge.import_class ? <span>{sentence(classWord(edge.import_class)!)}</span> : null}
      {edge.count > 1 ? <span>{plural(edge.count, 'name')}</span> : null}
      {edge.conditions[0] ? <span>{codeSentence(edge.conditions[0])}</span> : null}</p>
  </MarginRow>
}

/** Why a search along imports cannot claim to be complete. */
export function SearchGaps({ gaps }: { gaps: GapData }) {
  if (gaps.complete) return <p className="muted">No import on this search was left unresolved, and every file on it was read.</p>
  return <aside className="gap-note" aria-label="Limits of this search">
    <p><strong>There may be more.</strong></p>
    <CodeList codes={gaps.run_gaps} />
    {gaps.unknown_exits.length ? <Disclosure label={`${plural(gaps.unknown_exits.length, 'import')} not resolved`}><ul>{gaps.unknown_exits.slice(0, 200).map(edge => <li key={edge.key}><NodeButton id={edge.source_key} /> {verb(edge.kind)} <code>{visible(edge.target_text ?? 'unknown')}</code>. {codeSentence(edge.conditions[0] ?? '')}</li>)}</ul></Disclosure> : null}
    {gaps.coverage_gaps.length ? <Disclosure label={`${plural(gaps.coverage_gaps.length, 'file')} not fully read`}><ul>{gaps.coverage_gaps.slice(0, 200).map(key => <li key={key}><NodeButton id={key} /></li>)}</ul></Disclosure> : null}
  </aside>
}
