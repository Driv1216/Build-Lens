import { useState, type ReactNode } from 'react'
import { useMutation } from '@tanstack/react-query'
import { verifyImpact, type ImpactChange, type ImpactReport, type ImpactVerification } from '../../api/impact'
import { useProject } from '../../project/context'
import { Button, DataTable, Digest, ErrorNotice, Panel, StatusWord, Verdict, type Tone } from '../../ui'
import { CodeList, Disclosure } from '../evidence/Codes'
import { codeSentence } from '../evidence/codeText'
import { plural, sentence } from '../evidence/format'
import { visible } from '../evidence/visible'
import { Findings } from './Findings'
import { comparisonText, propertyText } from './words'

const STATUS: Record<string, { tone: Tone; text: string }> = {
  complete_for_scope: { tone: 'ok', text: 'Finished for what was asked' },
  evidence_incomplete: { tone: 'warn', text: 'Some evidence is missing' },
  budget_limited: { tone: 'warn', text: 'Stopped at a size limit' },
  deadline: { tone: 'warn', text: 'Stopped at the time limit' },
}
const PAGE = 20

export function ReportView({ report, saved, onKeep, keeping, keepError, children }: {
  report: ImpactReport
  /** True when the report was read from the saved ones, so its evidence can be checked again. */
  saved: boolean
  onKeep?: () => void; keeping?: boolean; keepError?: unknown
  /** Offers that belong to this result, such as preparing the files it could not read. */
  children?: ReactNode
}) {
  const { projectId, snapshotId, latest } = useProject()
  const check = useMutation({ mutationFn: () => verifyImpact(projectId, report.result_digest) })
  const status = STATUS[report.status] ?? { tone: 'warn' as const, text: sentence(report.status) }
  const read = report.authority?.old?.snapshot_id
  const elsewhere = Boolean(read && ![read, report.authority?.new?.snapshot_id].includes(snapshotId))
  const freshness = elsewhere ? <StatusWord tone="warn">Belongs to another snapshot</StatusWord>
    : check.data ? <StatusWord tone={check.data.freshness === 'current' ? 'ok' : 'warn'}>{check.data.freshness === 'current' ? 'Current for this snapshot' : 'Rests on an older analysis'}</StatusWord>
      : saved ? <StatusWord tone="none">Not checked since it was kept</StatusWord> : undefined
  return <>
    <section className="stack" aria-label="Result">
      {elsewhere ? <div className="notice notice-warn"><p className="notice-title">This result belongs to another snapshot.</p><p>The page now shows a different one. Run the analysis again to see it for {snapshotId === latest?.id ? 'the latest snapshot' : 'the snapshot you chose'}.</p></div> : null}
      <Verdict tone={status.tone} status={status.text} gaps={report.gaps.length} reason={report.findings.length
        ? <>{plural(report.findings.length, 'place')} to look at{report.changes.length ? `, from ${plural(report.changes.length, 'change')}` : ''}. The code connects to them. That is not proof that they break.</>
        : <>No affected place was found in what was analysed{report.changes.length ? `, from ${plural(report.changes.length, 'change')}` : ''}. That is not proof that there is none.</>}>
        <CodeList codes={report.gaps} /></Verdict>
      {children}
      <div className="row">
        {onKeep ? <><Button busy={keeping} onClick={onKeep}>Keep this report</Button><span className="muted">A kept report has its own address and can be checked again later.</span></> : null}
        {saved ? <Button busy={check.isPending} onClick={() => check.mutate()}>Check the evidence again</Button> : null}
      </div>
      {keepError ? <ErrorNotice error={keepError} title="The report could not be kept." /> : null}
      {check.error ? <ErrorNotice error={check.error} title="The evidence could not be checked." /> : null}
      {check.data ? <Checked value={check.data} /> : null}
    </section>
    <Findings findings={report.findings} changes={report.changes} freshness={freshness} />
    {report.changes.length ? <Changes changes={report.changes} /> : null}
    <Tests report={report} />
    {report.frontier.length ? <Disclosure label={`Where the analysis stopped (${report.frontier.length})`}>
      <p>Code beyond these points was not followed.</p>
      <ul className="impact-frontier">{report.frontier.slice(0, 100).map((item, index) => <li key={index}><code>{visible(frontierText(item))}</code></li>)}</ul>
      {report.frontier.length > 100 ? <p className="muted">{report.frontier.length - 100} more are not listed.</p> : null}
    </Disclosure> : null}
    <Disclosure label="Report record"><dl className="record">
      <dt>Report</dt><dd><Digest value={report.result_digest} label="report digest" /></dd>
      {report.architecture_rules ? <><dt>Architecture rules</dt><dd>Version {report.architecture_rules.version}, <Digest value={report.architecture_rules.digest} label="rule set digest" /></dd></> : null}
      <dt>Contract</dt><dd><code>{report.contract}</code></dd></dl></Disclosure>
  </>
}

function frontierText(item: unknown): string {
  if (typeof item === 'string') return item
  if (typeof item === 'object' && item !== null && 'subject' in item) return String(item.subject)
  return JSON.stringify(item)
}

const CHECKED: { key: 'integrity' | 'freshness' | 'compatibility' | 'evidence_verification' | 'analysis_completeness'; label: string; values: Record<string, [Tone, string]> }[] = [
  { key: 'integrity', label: 'Report', values: { verified: ['ok', 'Unchanged since it was kept'], partial: ['warn', 'Only part of it could be checked'], unverified_legacy: ['warn', 'Too old to be checked'] } },
  { key: 'evidence_verification', label: 'Evidence', values: { complete: ['ok', 'Every item was checked'], partial: ['warn', 'Some items could not be checked'] } },
  { key: 'freshness', label: 'Analysis it rests on', values: { current: ['ok', 'Still current'], stale: ['warn', 'Replaced by a newer one'] } },
  { key: 'compatibility', label: 'Rules of the analysis', values: { current: ['ok', 'Still the same'], changed: ['warn', 'Changed since'] } },
  { key: 'analysis_completeness', label: 'Analysis', values: Object.fromEntries(Object.entries(STATUS).map(([id, value]) => [id, [value.tone, value.text]])) },
]

function Checked({ value }: { value: ImpactVerification }) {
  return <div className="stack-tight" role="status"><dl className="record">{CHECKED.map(({ key, label, values }) => {
    const [tone, text] = values[value[key]] ?? ['warn', sentence(value[key])]
    return [<dt key={`${key}-t`}>{label}</dt>, <dd key={key}><StatusWord tone={tone}>{text}</StatusWord></dd>]
  })}</dl><CodeList codes={value.reasons} /></div>
}

function Changes({ changes }: { changes: ImpactChange[] }) {
  const [limit, setLimit] = useState(PAGE)
  return <Panel title="What changes">
    <ul className="statements">{changes.slice(0, limit).map(change => <li key={change.id} className="impact-change">
      <p><strong>{visible(change.entity ?? change.locator)}</strong>{change.field ? <> <code>{visible(change.field)}</code></> : null}</p>
      <p className="statement-meta"><span>{sentence(propertyText(change.property))} {comparisonText(change)}</span>{change.entity ? <span>{visible(change.locator)}</span> : null}</p>
      <div className="impact-sides"><Side title="Before" value={change.before} line={change.old_line} /><Side title="After" value={change.after} line={change.new_line} /></div>
    </li>)}</ul>
    {changes.length > limit ? <div className="row"><Button onClick={() => setLimit(limit + PAGE)}>Show more</Button><span className="muted">{limit} of {changes.length} shown</span></div> : null}
  </Panel>
}

function Side({ title, value, line }: { title: string; value: unknown; line?: number | null }) {
  return <div><p className="muted">{title}{line ? `, line ${line}` : ''}</p>
    {value === null || value === undefined ? <p>Not present</p>
      : typeof value === 'string' && /^[a-f0-9]{64}$/.test(value) ? <div><Digest value={value} label={`${title.toLowerCase()} fingerprint`} /></div>
        : typeof value === 'object' ? <Disclosure label="Recorded value" open={JSON.stringify(value).length < 400}><pre className="impact-record" tabIndex={0} role="region" aria-label={`Recorded value ${title.toLowerCase()} the change`}>{visible(JSON.stringify(value, null, 2))}</pre></Disclosure>
          : <p><code>{visible(String(value))}</code></p>}</div>
}

function Tests({ report }: { report: ImpactReport }) {
  if (!report.tests.length && !report.verification_gaps.length) return null
  return <Panel title="Tests">
    <p className="muted">Tests are found by reading them. None was run.</p>
    {report.tests.length ? <DataTable caption="Tests that touch the change" empty="No test was found." tall rows={report.tests} rowKey={item => `${item.origin}/${item.test}/${item.locator}`} columns={[
      { id: 'test', header: 'Test', cell: item => <>{visible(item.test)}<br /><code>{visible(item.locator)}</code></>, sortValue: item => item.test },
      { id: 'checks', header: 'Checks the change', cell: item => item.property_assertions.length ? `Yes, ${plural(item.property_assertions.length, 'assertion')}` : 'No assertion found', sortValue: item => item.property_assertions.length },
      { id: 'input', header: 'Input in the changed range', cell: item => item.matching_input === undefined ? 'none found' : <code>{item.matching_input}</code> },
      { id: 'ran', header: 'Run', cell: item => item.condition_specific_execution === 'unmeasured' ? 'not measured' : sentence(item.condition_specific_execution) },
    ]} /> : <p>No test that touches the change was found.</p>}
    {report.verification_gaps.length ? <section className="stack-tight"><h3>Changes without a test</h3>
      <ul>{report.verification_gaps.slice(0, 50).map((item, index) => <li key={`${item.origin}:${index}`}>{sentence(propertyText(item.property))} in <code>{visible(item.locator)}</code>. <span className="muted">{codeSentence(item.reason)}</span></li>)}</ul>
      {report.verification_gaps.length > 50 ? <p className="muted">{report.verification_gaps.length - 50} more are not listed.</p> : null}</section> : null}
  </Panel>
}
