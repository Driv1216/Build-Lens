import type { EntityDetail, Fact } from '../../api/semantic'
import { Digest, MarginRow, StatusWord, TierMark } from '../../ui'
import { Cite } from '../evidence/Cite'
import { Disclosure } from '../evidence/Codes'
import { Exhibit } from '../evidence/Exhibit'
import { words } from '../evidence/format'
import { useExhibit } from '../evidence/useExhibit'
import { visible } from '../evidence/visible'
import { BASIS, factGaps, factKey, factSource } from './factSource'

const shownFacts = (detail: EntityDetail) => [...detail.facts.filter(fact => fact.fact_kind !== 'relation'), ...detail.neighbor_facts]

/** Statements read from the code. Each one is an exhibit, numbered in reading order. */
export function Facts({ detail }: { detail: EntityDetail }) {
  const { open, show, close } = useExhibit()
  const all = shownFacts(detail)
  const own = all.length - detail.neighbor_facts.length
  const selected = all.find(fact => factKey(fact) === open)
  if (!all.length) return <p className="muted">No facts were recorded for this entity.</p>
  const row = (fact: Fact, index: number) => <MarginRow as="li" key={fact.fact_digest} margin={<TierMark tier={BASIS[fact.basis].tier} />}>
    <div className="statement-line">
      <p>{visible(fact.rendered_text)}</p>
      <Cite number={index + 1} target={{ locator: fact.source_refs[0]?.locator ?? detail.entity.locator }} open={open === factKey(fact)} onOpen={() => show(factKey(fact))} />
    </div>
    <p className="statement-meta"><span>{BASIS[fact.basis].short}</span><span>{words(fact.fact_kind)}</span><Verification fact={fact} /></p>
  </MarginRow>
  return <>
    <ol className="statements">{all.slice(0, own).map(row)}</ol>
    {detail.neighbor_facts.length ? <section className="stack"><h3>Imported declarations used here</h3>
      <ol className="statements" start={own + 1}>{detail.neighbor_facts.map((fact, index) => row(fact, own + index))}</ol></section> : null}
    {selected ? <FactExhibit detail={detail} fact={selected} number={all.indexOf(selected) + 1} onClose={close} /> : null}
  </>
}

function Verification({ fact }: { fact: Fact }) {
  if (fact.verification === 'verified') return <StatusWord tone="ok">Verified</StatusWord>
  return <StatusWord tone={fact.verification ? 'fail' : 'warn'}>{fact.verification ? 'Failed verification' : 'Not verified'}</StatusWord>
}

function FactExhibit({ detail, fact, number, onClose }: { detail: EntityDetail; fact: Fact; number: number; onClose: () => void }) {
  const met = fact.derived.met ?? []
  return <Exhibit id={factKey(fact)} title={`Exhibit ${number}`} tier={BASIS[fact.basis].tier} basis={BASIS[fact.basis].sentence}
    statement={<p>{visible(fact.rendered_text)}</p>} source={factSource(detail, fact)} reasons={detail.freshness_reasons} gaps={factGaps(detail, fact)} onClose={onClose}>
    {fact.fact_kind === 'recognizer_match' ? <p className="muted">Checks that were met: {met.map(words).join(', ') || 'none'}.</p> : null}
    <Disclosure label={`Source rows (${fact.source_refs.length})`}>
      <ul>{fact.source_refs.map(ref => <li key={`${ref.table}:${ref.id}`}><code>{ref.table}</code> <code>{visible(ref.locator)}</code> <code>{ref.id.slice(0, 8)}</code></li>)}</ul>
      <div>Fact <Digest value={fact.fact_digest} label="fact digest" /></div>
      <p className="muted">Written by <code>{fact.renderer_version}</code></p>
    </Disclosure>
  </Exhibit>
}
