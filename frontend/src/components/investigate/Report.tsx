import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { handoffInvestigation, inspectInvestigationReport, type Investigation } from '../../api/investigations'
import { keys } from '../../api/keys'
import { useOpenRecord } from '../../chat/context'
import { useProject } from '../../project/context'
import { AsyncView, Button, Digest, ErrorNotice, Panel, StatusWord, type Tone } from '../../ui'
import { Disclosure } from '../evidence/Codes'
import { codeSentence } from '../evidence/codeText'
import { plural, sentence } from '../evidence/format'
import { visible } from '../evidence/visible'
import { runKey } from './runKeys'

const LIMIT = 12
const INSPECTED: { key: 'integrity' | 'freshness' | 'evidence_verification' | 'evidence_availability' | 'contract_compatibility'; label: string; values: Record<string, [Tone, string]> }[] = [
  { key: 'integrity', label: 'Report', values: { intact: ['ok', 'Unchanged since it was written'], failed: ['fail', 'Does not match its fingerprint'] } },
  { key: 'freshness', label: 'Analysis it rests on', values: { current: ['ok', 'Still current'], historical_or_unavailable: ['warn', 'Replaced by a newer one, or not available'] } },
  { key: 'evidence_verification', label: 'Evidence', values: { replay_required: ['none', 'Not checked again. Open an exhibit to check it.'] } },
  { key: 'evidence_availability', label: 'What is kept', values: { producer_handles_and_selective_captures: ['none', 'Where each result came from, and parts of the results'] } },
  { key: 'contract_compatibility', label: 'Form of the report', values: { report_compatible_native_producers_require_replay: ['none', 'Can be read. Its evidence has to be checked separately.'] } },
]

export function Report({ state, report }: { state: Investigation; report: NonNullable<Investigation['report']> }) {
  const { projectId } = useProject()
  const client = useQueryClient()
  const openRecord = useOpenRecord()
  const [selected, setSelected] = useState<string[]>([])
  const inspection = useQuery({ queryKey: runKey(projectId, state.id, 'report', report.integrity_digest), queryFn: ({ signal }) => inspectInvestigationReport(projectId, state.id, signal) })
  const handoff = useMutation({
    mutationFn: () => handoffInvestigation(projectId, state, selected),
    onSuccess: plan => { void client.invalidateQueries({ queryKey: keys.plans(projectId) }); openRecord('plan', plan.id, `Plan from ${plural(selected.length, 'explanation')} of this investigation`) },
  })
  return <>
    <Panel title="Next">
      <p><strong>Check next:</strong> {visible(report.next_check)}</p>
      {report.surviving_alternatives.length ? <section className="stack-tight"><h3>Still possible</h3><ul>{report.surviving_alternatives.map(item => <li key={item}>{visible(codeSentence(item))}</li>)}</ul></section> : null}
      {state.hypotheses.length ? <fieldset className="stack-tight investigate-handoff"><legend>Take explanations into a plan</legend>
        {state.hypotheses.map(card => <label key={card.id} className="check-line"><input type="checkbox" checked={selected.includes(card.id)} disabled={!selected.includes(card.id) && selected.length >= LIMIT}
          onChange={event => setSelected(items => event.target.checked ? [...items, card.id] : items.filter(item => item !== card.id))} /><span>{visible(card.prediction)}</span></label>)}
        <div className="row"><Button busy={handoff.isPending} disabled={!selected.length} onClick={() => handoff.mutate()}>{selected.length ? `Plan from ${plural(selected.length, 'explanation')}` : 'Plan from these'}</Button>
          <span className="muted">{selected.length >= LIMIT ? `${LIMIT} is the limit. ` : ''}They enter the plan as open questions, not as facts.</span></div>
        {handoff.error ? <ErrorNotice error={handoff.error} title="The plan could not be created." /> : null}</fieldset> : null}
    </Panel>
    <Disclosure label="Stored report"><AsyncView query={inspection} loading="Checking the report…" errorTitle="The report could not be checked.">{value => <dl className="record">
      {INSPECTED.map(({ key, label, values }) => { const [tone, text] = values[value[key]] ?? ['warn', sentence(value[key])]; return [<dt key={`${key}-t`}>{label}</dt>, <dd key={key}><StatusWord tone={tone}>{text}</StatusWord></dd>] })}
      <dt>Digest</dt><dd><Digest value={report.integrity_digest} label="report digest" /></dd></dl>}</AsyncView></Disclosure>
  </>
}
