import { useQuery } from '@tanstack/react-query'
import { keys } from '../../api/keys'
import { getEntity, getEntry, type EntityDetail, type Entry, type Relation } from '../../api/semantic'
import { useProject } from '../../project/context'
import { Digest, StatusWord, Tabs } from '../../ui'
import { CodeList, Disclosure } from '../evidence/Codes'
import { lineRange, plural, sentence, words } from '../evidence/format'
import { HistoricalNotice, ReadView } from '../evidence/ReadView'
import { visible } from '../evidence/visible'
import { Facts } from './Facts'
import { Interpretation } from './Interpretation'
import { kindWord } from './kinds'
import { SourceView } from './SourceView'

export function EntityView({ entityKey, onSelect }: { entityKey: string; onSelect: (key: string) => void }) {
  const { projectId, snapshotId } = useProject()
  const detail = useQuery({ queryKey: keys.analysis(projectId, snapshotId, 'entity', entityKey), queryFn: ({ signal }) => getEntity(projectId, snapshotId, entityKey, signal) })
  const entry = useQuery({ queryKey: keys.analysis(projectId, snapshotId, 'interpretation', entityKey), queryFn: ({ signal }) => getEntry(projectId, snapshotId, entityKey, signal) })
  return <ReadView query={detail} loading="Loading the entity…" errorTitle="This entity could not be read.">{value => <>
    <div className="subject">
      <h2>{value.entity.kind === 'file' ? 'Whole file' : visible(value.entity.qualified_name ?? value.entity.name)}</h2>
      <p><code>{visible(value.entity.locator)}</code></p>
      <p className="facts-line"><span>{sentence(kindWord(value.entity))}</span>{value.entity.start_line ? <span>{sentence(lineRange(value.entity.start_line, value.entity.end_line))}</span> : null}
        {value.entity.language ? <span>{value.entity.language}</span> : null}
        {value.entity.stored_coverage === 'complete' ? null : <StatusWord tone="warn">Stored source {words(value.entity.stored_coverage)}</StatusWord>}</p>
    </div>
    <HistoricalNotice reasons={value.freshness_reasons} />
    {value.integrity_errors.length ? <div className="notice notice-fail" role="alert"><p className="notice-title">Part of this record failed verification.</p>
      <CodeList codes={value.integrity_errors} /></div> : null}
    {value.entity.limitations.length ? <aside className="gap-note" aria-label="Limits of this entity"><CodeList codes={value.entity.limitations} /></aside> : null}
    <Tabs label="Entity" tabs={[
      { id: 'facts', label: 'Facts', content: () => <Facts detail={value} /> },
      { id: 'source', label: 'Source', content: () => <SourceView detail={value} cited={quotedLines(entry.data)} /> },
      { id: 'relations', label: 'Relations', content: () => <Relations detail={value} onSelect={onSelect} /> },
      { id: 'interpretation', label: 'Interpretation', content: () => <Interpretation key={entityKey} detail={value} entry={entry} /> },
      { id: 'coverage', label: 'Coverage', content: () => <Coverage detail={value} /> },
    ]} />
  </>}</ReadView>
}

function quotedLines(entry: Entry | undefined): Set<number> {
  const lines = new Set<number>()
  for (const claim of entry?.interpretation?.claims ?? []) {
    for (const citation of claim.citations) {
      if (citation.kind !== 'chunk' || !citation.quote || !citation.start_line) continue
      const count = citation.quote.split(/\r\n|\r|\n/).length
      for (let line = citation.start_line; line < citation.start_line + count; line += 1) lines.add(line)
    }
  }
  return lines
}

const NOT_SEARCHED = 'Only references inside the same file and direct imports are recorded here.'

function Relations({ detail, onSelect }: { detail: EntityDetail; onSelect: (key: string) => void }) {
  const list = (title: string, items: Relation[], keyOf: (item: Relation) => string | null, none: string) => <section className="stack">
    <h3>{title}</h3>
    {items.length ? <ul className="statements">{items.map(item => {
      const key = keyOf(item)
      return <li key={`${item.kind}:${item.fact_digest}`} className="margin-row"><div className="margin">{sentence(item.kind)}</div><div className="relation-target">
        {key ? <button type="button" className="text-button" onClick={() => onSelect(key)}>{visible(detail.related[key] ?? key)}</button> : <code>{visible(item.target_text ?? 'not recorded')}</code>}
        {item.resolution_status && !['resolved', 'same_file', 'imported'].includes(item.resolution_status) ? <p className="muted">{RESOLUTION[item.resolution_status] ?? sentence(item.resolution_status)}</p> : null}
      </div></li>
    })}</ul> : <p className="muted">{none}</p>}
  </section>
  const limited = detail.entity.limitations.includes('SYNTAX_ONLY')
  const nothing = limited ? 'Not known. References are not read for this language.' : 'None recorded.'
  return <div className="stack">
    <p className="muted">{NOT_SEARCHED} For calls across files, use Flows.</p>
    {list('Points to', detail.outgoing, item => item.target_entity_key, nothing)}
    {list('Pointed to by', detail.incoming, item => item.source_entity_key, nothing)}
  </div>
}

const RESOLUTION: Record<string, string> = {
  external: 'Outside this repository.',
  ambiguous: 'Several files fit, so none is chosen.',
  not_found: 'No matching file in this snapshot.',
  unresolved: 'The target could not be determined.',
  not_attempted: 'Resolution was not attempted.',
}

function Coverage({ detail }: { detail: EntityDetail }) {
  const { entity, gaps } = detail
  const reasons = [entity.coverage_reason, entity.context_reason].filter((item): item is string => Boolean(item))
  return <div className="stack">
    <dl className="record">
      <dt>Stored source</dt><dd>{sentence(entity.stored_coverage)}</dd>
      <dt>Text not stored</dt><dd>{typeof gaps.characters === 'number' ? `${plural(gaps.characters, 'whitespace character')} in ${plural(gaps.count ?? 0, 'gap')}` : 'not measured'}</dd>
      <dt>Context for a model</dt><dd>{CONTEXT[entity.context_coverage]}</dd>
      <dt>Size sent</dt><dd>{entity.package_digest ? `${entity.package_bytes.toLocaleString()} bytes` : 'nothing would be sent'}</dd>
      <dt>Left out</dt><dd>{detail.omitted.length ? detail.omitted.map(item => lineRange(item.start_line, item.end_line) || 'a part without lines').join(', ') : 'nothing'}</dd>
    </dl>
    {reasons.length ? <section className="stack"><h3>Why it is limited</h3><CodeList codes={reasons} /></section> : null}
    <Disclosure label="Identifiers">
      <p>Entity <code>{visible(entity.entity_key)}</code></p>
      {entity.package_digest ? <div>Context package <Digest value={entity.package_digest} label="package digest" /></div> : null}
    </Disclosure>
  </div>
}

const CONTEXT = { full: 'Whole source', outline: 'Own source, with members as signatures', not_eligible: 'Not eligible' }
