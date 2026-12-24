import { useState, type ReactNode } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'
import type { Tier } from '../../api/architecture'
import { processingChunk } from '../../api/processing'
import { pinned } from '../../api/query'
import { getToolReceipt, readPlanFile, type Evidence, type PlanContent } from '../../api/planning'
import { useProject } from '../../project/context'
import { AsyncView, Button, Digest, ErrorNotice } from '../../ui'
import { Cite } from '../evidence/Cite'
import { CodeList, Disclosure } from '../evidence/Codes'
import { plural, sentence } from '../evidence/format'
import { Exhibit, type ExhibitSource } from '../evidence/Exhibit'
import { useLink } from '../evidence/useLink'
import { visible } from '../evidence/visible'

const TIERS: readonly string[] = ['observed', 'derived', 'inferred', 'unknown']
const REPLAY: Record<string, string> = {
  native: 'Kept in the analysis, and can be read again.', matching_bytes: 'Can be checked while the file has the same content.',
  recompute: 'Can only be checked by computing it again.', transient: 'Was seen once and is not kept.',
}

/** The tool names a tier for relations. Source is observed; every other result is at best derived. */
function tierOf(evidence: Evidence, native: Record<string, unknown> | undefined): Tier {
  if (typeof native?.tier === 'string' && TIERS.includes(native.tier)) return native.tier as Tier
  return evidence.kind === 'chunk' || evidence.kind === 'artifact' || evidence.kind === 'declaration' ? 'observed' : 'derived'
}

export function PlanExhibit({ evidence, number, content, freshness, onClose }: { evidence: Evidence; number: number; content: PlanContent; freshness?: ReactNode; onClose: () => void }) {
  const { projectId, snapshotId } = useProject()
  const link = useLink()
  const snapshot = content.intent.snapshot_id
  const analysis = content.analysis.find(item => item.evidence_ids?.includes(evidence.id))
  const native = analysis?.relationships?.find(item => item.key === evidence.key) ?? analysis?.facts?.find(item => item.id === evidence.key)
  const run = evidence.authority?.processing
  const stored = evidence.kind === 'chunk' && typeof run === 'string'
  const chunk = useQuery({ queryKey: ['project', projectId, 'chunk', snapshot, evidence.key, run], enabled: stored, ...pinned, queryFn: ({ signal }) => processingChunk(projectId, snapshot, evidence.key, String(run), signal) })
  const file = useMutation({ mutationFn: () => readPlanFile(projectId, snapshot, evidence.locator!, evidence.line ?? 1) })
  const receipt = useQuery({ queryKey: ['project', projectId, 'receipt', snapshot, evidence.receipt], enabled: Boolean(evidence.receipt), ...pinned, queryFn: ({ signal }) => getToolReceipt(projectId, snapshot, evidence.receipt, signal) })
  const tier = tierOf(evidence, native)

  let source: ExhibitSource | null = evidence.locator ? { locator: evidence.locator, start: evidence.line, missing: 'The text was not stored with this plan.' } : null
  if (stored && source) {
    const value = chunk.data
    source = value && (value.content_hash !== evidence.digest || typeof value.content !== 'string') ? { ...source, missing: 'The stored text does not match this evidence, so it is withheld.' }
      : value ? { locator: evidence.locator!, start: value.span.start_line, end: value.span.end_line, text: value.content }
        : { ...source, missing: chunk.error ? 'The stored text could not be read.' : 'Loading the stored text…' }
  } else if (file.data !== undefined && source) source = { ...source, start: evidence.line ?? 1, text: file.data, cited: new Set(evidence.line ? [evidence.line] : []) }

  const gaps = !evidence.receipt ? ['No record of the tool is kept, so its limits are unknown.'] : receipt.data ? receipt.data.gaps
    : [receipt.error ? 'The record of the tool could not be read, so its limits are unknown.' : 'Reading the record of the tool…']
  return <Exhibit id={evidence.id} title={`Exhibit ${number}`} tier={tier} gaps={gaps} source={source} onClose={onClose}
    freshness={freshness ?? (snapshot !== snapshotId ? 'Belongs to the snapshot the plan was made for' : undefined)}
    basis={tier === 'observed' ? 'Written in the source.' : `Worked out by a tool of BuildLens${evidence.kind ? ` (${evidence.kind.replaceAll('_', ' ')})` : ''}.`}
    statement={evidence.observation ? <p>{visible(evidence.observation)}</p> : null}>
    {!stored && evidence.locator && evidence.kind !== 'impact_report' && file.data === undefined ? <div className="stack-tight"><div className="row"><Button busy={file.isPending} onClick={() => file.mutate()}>Read the source</Button></div>
      <p className="muted">Reads the file and compares it with its fingerprint.</p>{file.error ? <ErrorNotice error={file.error} title="The source could not be read." /> : null}</div> : null}
    {evidence.kind === 'impact_report' ? <p><Link to={link('impact', { report: evidence.key })}>Open the impact report</Link></p> : null}
    <dl className="record exhibit-record"><dt>Tool</dt><dd>{receipt.data ? `${sentence(receipt.data.name)}, ${receipt.data.outcome.replaceAll('_', ' ')}` : evidence.tool ? sentence(evidence.tool) : 'not recorded'}</dd>
      <dt>Checking it</dt><dd>{REPLAY[evidence.replay] ?? sentence(evidence.replay)}</dd>
      {evidence.digest ? <><dt>Fingerprint</dt><dd><Digest value={evidence.digest} label="evidence digest" /></dd></> : null}</dl>
    <Disclosure label="Recorded evidence"><pre className="plan-record" tabIndex={0} role="region" aria-label={`Recorded evidence of exhibit ${number}`}>{visible(JSON.stringify({ key: evidence.key, authority: evidence.authority, ...(native ? { observation: native } : {}) }, null, 2))}</pre></Disclosure>
  </Exhibit>
}

/** Everything the plan has read, in the order it is numbered, and the tools that read it. */
export function EvidenceRecord({ content, open, onOpen }: { content: PlanContent; open: string | null; onOpen: (id: string) => void }) {
  const [limit, setLimit] = useState(50)
  const items = content.evidence
  return <div className="stack">
    {items.length ? <ul className="statements">{items.slice(0, limit).map((item, index) => <li key={item.id} className="plan-row"><div className="statement-line">
      <p>{item.locator ? <code>{visible(item.locator)}</code> : sentence(item.kind)}{item.line ? <span className="muted"> line {item.line}</span> : null}</p>
      <Cite number={index + 1} target={{ locator: item.locator ?? sentence(item.kind).toLowerCase(), start: item.line, end: item.line }} open={open === item.id} onOpen={() => onOpen(item.id)} /></div>
      <p className="statement-meta">{item.locator ? <span>{sentence(item.kind)}</span> : null}{item.observation ? <span>{visible(item.observation.slice(0, 200))}</span> : null}</p></li>)}</ul>
      : <p className="muted">No evidence has been collected.</p>}
    {items.length > limit ? <div className="row"><Button onClick={() => setLimit(limit + 50)}>Show more</Button><span className="muted">{limit} of {items.length} shown</span></div> : null}
    {content.receipts.length ? <Tools ids={content.receipts} snapshot={content.intent.snapshot_id} /> : null}
  </div>
}

function Tools({ ids, snapshot }: { ids: string[]; snapshot: string }) {
  const [open, setOpen] = useState(false)
  return <details className="disclosure" onToggle={event => setOpen(event.currentTarget.open)}><summary>{plural(ids.length, 'tool call')}</summary>
    {open ? <ol className="disclosure-body plan-tools">{ids.map(id => <Tool key={id} id={id} snapshot={snapshot} />)}</ol> : null}</details>
}

function Tool({ id, snapshot }: { id: string; snapshot: string }) {
  const { projectId } = useProject()
  const receipt = useQuery({ queryKey: ['project', projectId, 'receipt', snapshot, id], ...pinned, queryFn: ({ signal }) => getToolReceipt(projectId, snapshot, id, signal) })
  return <li><AsyncView query={receipt} loading="Reading the record…" errorTitle="The record could not be read.">{value => <>
    <p>{sentence(value.name)}, {value.outcome.replaceAll('_', ' ')}, {value.elapsed_ms.toLocaleString()} ms</p><CodeList codes={[...value.code ? [value.code] : [], ...value.gaps]} /></>}</AsyncView></li>
}
