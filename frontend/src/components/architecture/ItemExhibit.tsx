import { getEvidence, getNode } from '../../api/architecture'
import { getEntity } from '../../api/semantic'
import { Exhibit, type ExhibitSource } from '../evidence/Exhibit'
import { excerpt } from '../evidence/excerpt'
import { TIER_BASIS } from '../evidence/tiers'
import { visible } from '../evidence/visible'
import { factSource } from '../explore/factSource'
import { useArch } from './useScope'
import type { Item } from './words'

/** The recorded statement of one relation or finding, over the source lines it was read from. */
export function ItemExhibit({ item, number, revision, reasons, onClose }: { item: Item; number: number; revision: string; reasons: readonly string[]; onClose: () => void }) {
  const digests = item.evidence.filter(link => link.source === 'architecture').map(link => link.digest).slice(0, 5)
  const catalog = new Set(item.evidence.filter(link => link.source === 'catalog').map(link => link.digest))
  const records = useArch(revision, ['evidence', digests], (project, snapshot, signal) => Promise.all(digests.map(digest => getEvidence(project, snapshot, digest, signal))), digests.length > 0)
  const file = useArch(revision, ['source-of', item.module], async (project, snapshot, signal) => {
    const { node } = await getNode(project, snapshot, item.module!, signal)
    return node.catalog_entity_key ? getEntity(project, snapshot, node.catalog_entity_key, signal) : null
  }, item.module !== undefined)
  const locator = item.module?.replace(/^module:/, '')
  const sources = new Map<string, ExhibitSource>()
  const add = (source: ExhibitSource | null) => { if (source && sources.size < 5) sources.set(`${source.locator}:${source.start}`, source) }
  if (file.data) {
    for (const fact of file.data.facts) if (catalog.has(fact.fact_digest)) add(factSource(file.data, fact))
    const lines = [item.line, ...(records.data ?? []).map(record => record.rendered_text && locator && record.rendered_text.startsWith(`${locator}:`) ? parseInt(record.rendered_text.slice(locator.length + 1), 10) : undefined)]
    for (const line of lines) {
      const part = line ? file.data.evidence.find(chunk => chunk.verified !== false && chunk.content !== null && chunk.start_line <= line && line <= chunk.end_line) : undefined
      if (line && part) add({ locator: locator!, start: line, cited: new Set([line]), ...excerpt(part.content!, part.start_line, line, line) })
    }
  }
  if (!sources.size && locator) {
    add({ locator, missing: file.isPending || records.isLoading ? 'Loading the source…' : file.error ? 'The source of this file could not be read.' : 'The record names this file, but no stored line of it.' })
  }
  const failed = records.data?.some(record => record.rendered_text === null) || records.error
  return <Exhibit id={item.id} title={`Exhibit ${number}`} tier={item.tier} basis={TIER_BASIS[item.tier]} statement={<p>{item.statement}</p>}
    source={[...sources.values()]} reasons={reasons} gaps={[...item.gaps, ...(failed ? ['A recorded text failed verification, so it is withheld.'] : [])]} onClose={onClose}>
    {records.data?.some(record => record.rendered_text) ? <section className="exhibit-part"><h3>Recorded statement</h3>
      {records.data.map(record => record.rendered_text ? <p key={record.digest}>{visible(record.rendered_text)}</p> : null)}</section> : null}
  </Exhibit>
}
