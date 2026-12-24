import type { ReactNode } from 'react'
import type { Tier } from '../../api/architecture'
import { useProject } from '../../project/context'
import { EvidenceRail } from '../../shell/EvidenceRail'
import { SourceLines, StatusWord, TierMark, snapshotRevision, snapshotSummary } from '../../ui'
import { CodeList } from './Codes'
import { lineRange, when } from './format'
import { visible } from './visible'

export type ExhibitSource = {
  locator: string; start?: number | null; end?: number | null
  /** Stored text, or null when it is withheld or was never stored. */
  text?: string | null
  textStart?: number
  cited?: ReadonlySet<number>
  /** Why there is no text. */
  missing?: string
}

/**
 * One exhibit: how it is known, the source it rests on, the snapshot and freshness it holds for,
 * and what limits it. Every page opens the same frame, so the parts are always in the same place.
 */
export function Exhibit({ id, title, tier, basis, statement, source, reasons = [], freshness, gaps, contradicts, children, onClose }: {
  /** The selection key, so focus follows a change of exhibit. */
  id: string
  title: string
  tier: Tier
  /** One sentence: what this tier rests on here. */
  basis: ReactNode
  statement?: ReactNode
  source?: ExhibitSource | ExhibitSource[] | null
  /** Why the run is out of date. Empty means current. */
  reasons?: readonly string[]
  /** Replaces the freshness line when the page cannot say whether the exhibit is current. */
  freshness?: ReactNode
  gaps: readonly string[]
  /** Recorded evidence against the statement. */
  contradicts?: ReactNode
  children?: ReactNode
  onClose: () => void
}) {
  const { snapshot, pinned } = useProject()
  const sources = source ? Array.isArray(source) ? source : [source] : []
  return <EvidenceRail title={title} exhibit={id} onClose={onClose}>
    <div className="exhibit-tier"><TierMark tier={tier} /><p>{basis}</p></div>
    {statement ? <div className="exhibit-statement">{statement}</div> : null}
    {contradicts ? <section className="exhibit-part exhibit-against"><h3>Evidence against</h3>{contradicts}</section> : null}
    {sources.map((item, index) => <section className="exhibit-part" key={`${item.locator}:${item.start ?? ''}:${index}`}>
      <h3>{sources.length > 1 ? `Source ${index + 1}` : 'Source'}</h3>
      <p><code>{visible(item.locator)}</code>{item.start ? <span className="muted"> {lineRange(item.start, item.end)}</span> : null}</p>
      {typeof item.text === 'string'
        ? <SourceLines text={visible(item.text.replace(/\r?\n$/, ''))} start={item.textStart ?? item.start ?? 1} cited={item.cited} label={`Source of exhibit, ${item.locator} ${lineRange(item.start, item.end)}`} />
        : <p className="muted">{item.missing ?? 'No source text is stored for this exhibit.'}</p>}
    </section>)}
    <section className="exhibit-part"><h3>What limits it</h3>
      {gaps.length ? <CodeList codes={gaps} /> : <p className="muted">No limiting gap is recorded.</p>}</section>
    <dl className="record exhibit-record">
      <dt>Snapshot</dt><dd>{snapshot ? <>#{snapshot.sequence}{pinned ? '' : ' (latest)'} · {when(snapshot.scan_completed_at)}<br /><span className="muted">{snapshotRevision(snapshotSummary(snapshot))}</span></> : 'not recorded'}</dd>
      <dt>Freshness</dt><dd>{freshness ?? (reasons.length ? <><StatusWord tone="warn">Out of date</StatusWord><CodeList codes={reasons} /></> : <StatusWord tone="ok">Current for this snapshot</StatusWord>)}</dd>
    </dl>
    {children}
  </EvidenceRail>
}
