import type { BuildObligation, VerificationReport } from '../../api/build'
import { DataTable, StatusWord, Verdict } from '../../ui'
import { originWord, outcomeWord, regressionText, reportGaps, reportWord, TIERS, verdictReason } from './words'

/** One verdict with everything that limits it. Version 1 reports have no origins and no regression record. */
export function Report({ report, obligations }: { report: VerificationReport; obligations: BuildObligation[] }) {
  const { word, tone, reason } = reportWord(report.status)
  const gaps = reportGaps(report, obligations)
  const regression = regressionText(report.regression)
  const old = report.version !== 'build-verification.v2'
  const find = (id: string) => obligations.find(item => item.id === id)
  return <>
    <Verdict tone={tone} status={word} reason={reason} gaps={gaps.length}>{gaps.length ? <ul>{gaps.map(gap => <li key={gap}>{gap}</li>)}</ul> : null}</Verdict>
    <dl className="record">
      <dt>Repository checks</dt><dd><span className={`tone-${regression.tone === 'none' ? 'text' : regression.tone}`}>{regression.word}</span></dd>
      <dt>Impact review</dt><dd>{report.scope?.material_impact_resolved === undefined ? 'Not recorded' : report.scope.material_impact_resolved ? 'Recorded by the owner for the exact changed files' : 'Not recorded'}</dd>
    </dl>
    {report.requirements?.length ? <DataTable caption="New behaviour the owner asked for" rows={report.requirements} rowKey={item => item.requirement} empty="" columns={[
      { id: 'requirement', header: 'Requirement', cell: item => obligations.find(entry => entry.source_requirement === item.requirement)?.property ?? item.requirement },
      { id: 'origin', header: 'Evidence', cell: item => { const origin = originWord(item.origin); return <StatusWord tone={origin.tone}>{origin.word}</StatusWord> } },
    ]} /> : null}
    {old ? <p className="muted">This report predates the check of whether each requirement failed before the change, so it does not show that.</p> : null}
    {report.obligations?.length ? <DataTable caption="Obligations" rows={report.obligations} rowKey={item => item.obligation} empty="" columns={[
      { id: 'property', header: 'Obligation', cell: item => find(item.obligation)?.property ?? <code>{item.obligation}</code> },
      { id: 'outcome', header: 'Outcome', cell: item => { const outcome = outcomeWord(item.outcome); return <StatusWord tone={outcome.tone}>{outcome.word}</StatusWord> } },
      { id: 'reason', header: 'Why', cell: item => verdictReason(item.reason) },
      { id: 'tier', header: 'Needs at least', cell: item => TIERS[item.required_tier] ?? 'Not recorded' },
      { id: 'needed', header: 'Needed', cell: item => item.mandatory ? 'Mandatory' : 'Supplemental' },
    ]} /> : null}
  </>
}
