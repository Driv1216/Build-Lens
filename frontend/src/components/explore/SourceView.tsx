import type { EntityDetail, EvidenceChunk } from '../../api/semantic'
import { SourceLines } from '../../ui'
import { plural } from '../evidence/format'
import { visible } from '../evidence/visible'

/** Source assembled from stored, hash-verified parts. Nothing is read from the repository. */
export function SourceView({ detail, cited }: { detail: EntityDetail; cited: ReadonlySet<number> }) {
  const outline = detail.entity.context_coverage === 'outline'
  const included = new Set(detail.package_chunks)
  const chunks = [...detail.evidence].sort((a, b) => a.start_offset - b.start_offset)
  if (!chunks.length) return <p className="muted">No source text is stored for this entity.</p>
  return <div className="source-parts">
    {outline ? <p className="muted">This entity is larger than one model request. Dimmed parts would be sent as signatures only.</p> : null}
    {cited.size ? <p className="muted">Marked lines are quoted by the current model interpretation.</p> : null}
    {chunks.map((chunk, index) => <div key={chunk.chunk_id}>
      {index > 0 && chunk.start_offset > chunks[index - 1].end_offset ? <p className="source-gap">{plural(chunk.start_offset - chunks[index - 1].end_offset, 'whitespace character')} not stored</p> : null}
      <Part chunk={chunk} omitted={outline && !included.has(chunk.stable_key)} cited={cited} />
    </div>)}
  </div>
}

function Part({ chunk, omitted, cited }: { chunk: EvidenceChunk; omitted: boolean; cited: ReadonlySet<number> }) {
  if (chunk.verified === false || chunk.content === null) {
    return <p role="alert">Lines {chunk.start_line}–{chunk.end_line} failed verification, so their text is withheld.</p>
  }
  return <div className={omitted ? 'source-omitted' : undefined}>
    <SourceLines text={visible(chunk.content.replace(/\r?\n$/, ''))} start={chunk.start_line} cited={cited} label={`Lines ${chunk.start_line}–${chunk.end_line}${omitted ? ', signatures only for a model' : ''}`} />
  </div>
}
