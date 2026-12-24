import type { ReactNode } from 'react'
import type { ContextEvidence, RetrievalHit } from '../../api/embeddings'
import { Digest } from '../../ui'
import { Disclosure } from '../evidence/Codes'
import { lineSet } from '../evidence/excerpt'
import { Exhibit } from '../evidence/Exhibit'
import { visible } from '../evidence/visible'

type Part = Pick<RetrievalHit, 'locator' | 'span' | 'content' | 'kind' | 'heading_path' | 'json_path' | 'stable_key' | 'content_hash'> & Partial<Pick<ContextEvidence, 'unit_anchor' | 'part_index'>>

/** Lines of a stored part. A part can start or end inside a line. */
function partSource(part: Part) {
  const { start_line, end_line } = part.span
  return { locator: part.locator, start: start_line, end: end_line, text: part.content, textStart: start_line, cited: lineSet(start_line, end_line) }
}

/** One stored part of the repository, opened from a search result or an answer. */
export function PartExhibit({ id, number, part, basis, statement, reasons, gaps = [], children, onClose }: {
  id: string; number: number; part: Part; basis: string; statement?: ReactNode; reasons?: string[]; gaps?: string[]; children?: ReactNode; onClose: () => void
}) {
  return <Exhibit id={id} title={`Exhibit ${number}`} tier="observed" basis={basis} statement={statement} source={partSource(part)} reasons={reasons} gaps={gaps} onClose={onClose}>
    {children}
    <Disclosure label="Identifiers"><dl className="record">
      <dt>Kind</dt><dd>{part.kind.replaceAll('_', ' ')}</dd>
      {part.heading_path.length ? <><dt>Heading</dt><dd>{visible(part.heading_path.join(' › '))}</dd></> : null}
      {part.json_path ? <><dt>JSON path</dt><dd><code>{visible(part.json_path)}</code></dd></> : null}
      {part.unit_anchor ? <><dt>Unit</dt><dd><code>{visible(part.unit_anchor)}</code>, part {part.part_index}</dd></> : null}
      <dt>Part</dt><dd><Digest value={part.stable_key} label="part key" /></dd>
      <dt>Content</dt><dd><Digest value={part.content_hash} label="content hash" /></dd>
    </dl></Disclosure>
  </Exhibit>
}
