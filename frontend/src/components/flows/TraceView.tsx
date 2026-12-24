import { useQuery, keepPreviousData } from '@tanstack/react-query'
import { getTrace, type FlowTrace } from '../../api/flow'
import { keys } from '../../api/keys'
import { useProject } from '../../project/context'
import { SelectField, StatusWord, Tabs, TierMark } from '../../ui'
import { CodeList, Disclosure } from '../evidence/Codes'
import { codeSentence } from '../evidence/codeText'
import { plural, sentence } from '../evidence/format'
import { HistoricalNotice, ReadView } from '../evidence/ReadView'
import { useAddress, useExhibit } from '../evidence/useExhibit'
import { visible } from '../evidence/visible'
import { Explanation } from './Explanation'
import { GAP_TEXT, hopsById, STATUS_TEXT } from './format'
import { StepCite } from './StepCite'
import { StepExhibit } from './StepExhibit'
import { Conditions, Lanes, Outline, Responses } from './views'

const DEPTHS = [4, 8, 16, 24, 48, 64]

export function TraceView({ entry, revision }: { entry: string; revision: string }) {
  const { projectId, snapshotId } = useProject()
  const [params, change] = useAddress()
  const direction = params.get('direction') === 'backward' ? 'backward' : 'forward'
  const depth = Math.min(64, Math.max(1, Number(params.get('depth')) || 24))
  const trace = useQuery({
    queryKey: keys.analysis(projectId, snapshotId, 'trace', revision, entry, direction, depth),
    queryFn: ({ signal }) => getTrace(projectId, snapshotId, entry, direction, depth, signal),
    // This component is remounted for another entry, so only the same entry's trace can stay.
    placeholderData: keepPreviousData,
  })
  return <>
    <ReadView query={trace} loading="Following the calls…" errorTitle="This trace could not be shown.">{value => <TraceHead trace={value} />}</ReadView>
    <div className="controls">
      <SelectField label="Direction" value={direction} onChange={event => change({ direction: event.target.value === 'backward' ? 'backward' : null, evidence: null, step: null })}>
        <option value="forward">What it leads to</option><option value="backward">What leads to it</option></SelectField>
      <SelectField label="Depth limit" value={depth} onChange={event => change({ depth: event.target.value === '24' ? null : event.target.value, evidence: null, step: null })}>
        {[...new Set([...DEPTHS, depth])].sort((a, b) => a - b).map(value => <option key={value} value={value}>{value} calls</option>)}</SelectField>
      <label className="check-line"><input type="checkbox" checked={params.get('refuted') === 'hide'} onChange={event => change({ refuted: event.target.checked ? 'hide' : null }, { replace: true })} /> Hide steps whose conditions contradict</label>
    </div>
    {trace.data ? <div aria-busy={trace.isPlaceholderData}><TraceBody trace={trace.data} request={{ entry, direction, depth }} /></div> : null}
  </>
}

function TraceHead({ trace }: { trace: FlowTrace }) {
  const start = trace.hops[0]
  const status = STATUS_TEXT[trace.status] ?? { tone: 'warn' as const, text: sentence(trace.status) }
  return <div className="subject">
    <h2>{visible(start?.label ?? 'Unnamed entry')}</h2>
    {start?.locator ? <p><code>{visible(start.locator)}</code></p> : null}
    <p className="facts-line"><StatusWord tone={status.tone}>{status.text}</StatusWord><span>{plural(trace.steps.length, 'step')}</span>
      <span className="row">Weakest link <TierMark tier={trace.path_tier} /></span></p>
  </div>
}

function TraceBody({ trace, request }: { trace: FlowTrace; request: { entry: string; direction: 'forward' | 'backward'; depth: number } }) {
  const [params] = useAddress()
  const { open, close } = useExhibit('step')
  const selected = trace.steps.find(step => step.id === open)
  return <div className="stack">
    <HistoricalNotice reasons={trace.freshness_reasons} />
    <Limits trace={trace} />
    <Tabs label="Trace" param="view" tabs={[
      { id: 'outline', label: 'Steps', content: () => <Outline trace={trace} hideRefuted={params.get('refuted') === 'hide'} /> },
      { id: 'lanes', label: 'Lanes', content: () => <Lanes trace={trace} /> },
      { id: 'responses', label: 'Responses', content: () => <Responses trace={trace} /> },
      { id: 'branches', label: 'Conditions', content: () => <Conditions trace={trace} /> },
      { id: 'explanation', label: 'Explanation', content: () => <Explanation trace={trace} request={request} /> },
    ]} />
    {selected ? <StepExhibit trace={trace} step={selected} onClose={close} /> : null}
  </div>
}

/** Where the trail ends, before the steps. An open end is never presented as "nothing there". */
function Limits({ trace }: { trace: FlowTrace }) {
  const hops = hopsById(trace)
  if (!trace.caveats.length && !trace.gaps.length && !trace.absence.length) return null
  const shown = trace.gaps.slice(0, 200)
  return <aside className="gap-note" aria-label="Limits of this trace">
    <CodeList codes={trace.caveats} />
    {trace.absence.map(claim => <p key={claim.hop}>{claim.verdict === 'no_callers_in_model'
      ? <>Nothing in the code model calls <strong>{visible(hops.get(claim.hop)?.label ?? claim.hop)}</strong>. Every file of its language was read and has no dynamic call.</>
      : <>Whether anything calls <strong>{visible(hops.get(claim.hop)?.label ?? claim.hop)}</strong> cannot be determined. {claim.reasons.map(codeSentence).join(' ')}</>}</p>)}
    {trace.gaps.length ? <Disclosure label={`${plural(trace.gaps.length, 'place')} where the trail ends`}>
      <ul className="trace-gaps">{shown.map((gap, index) => <li key={index}>
        <span>{GAP_TEXT[gap.kind ?? ''] ?? sentence(gap.kind ?? 'gap')}{gap.hop ? <>: <strong>{visible(hops.get(gap.hop)?.label ?? gap.hop)}</strong></> : null}. {(gap.reasons ?? []).map(codeSentence).join(' ')}</span>
        {gap.step ? <StepCite trace={trace} id={gap.step} /> : null}</li>)}</ul>
      {trace.gaps.length > shown.length ? <p className="muted">{trace.gaps.length - shown.length} more are not listed.</p> : null}
    </Disclosure> : null}
  </aside>
}
