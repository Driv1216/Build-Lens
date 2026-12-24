import { useState, type FormEvent } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'
import { getLabStatus, listExperiments, probe, type ExperimentConfig, type LabResult } from '../../api/lab'
import { useProject } from '../../project/context'
import { useDraft } from '../../session/context'
import { AsyncView, Button, ErrorNotice, Panel, TextField } from '../../ui'
import { CodeList } from '../evidence/Codes'
import { useExhibit } from '../evidence/useExhibit'
import { visible } from '../evidence/visible'
import { itemKey, labKey } from './labKeys'
import { ProbeExhibit } from './ProbeExhibit'
import { ProbeResult, RankComparison } from './ProbeResult'
import { SnapshotNotice } from './SnapshotNotice'
import { useLabLink } from './useLabLink'

const LIMIT = 3

export function ProbeWorkbench() {
  const { projectId, snapshotId } = useProject()
  const link = useLabLink()
  const { open, show, close } = useExhibit()
  const [question, setQuestion] = useDraft(`lab-question/${projectId}`)
  const [selected, setSelected] = useState<string[]>([])
  const stored = useQuery({ queryKey: labKey('experiments'), queryFn: ({ signal }) => listExperiments(signal) })
  const status = useQuery({ queryKey: labKey('status'), queryFn: ({ signal }) => getLabStatus(signal) })
  const run = useMutation({ mutationFn: (configs: ExperimentConfig[]) => probe(projectId, snapshotId, question.trim(), configs) })
  // An answer to an earlier question must never appear under a new one.
  const edited = () => { run.reset(); if (open) close() }
  const reasons = (pipeline: string) => status.data?.pipelines.find(item => item.id === pipeline && !item.available)?.reasons ?? []
  const usable = stored.data?.experiments.flatMap(item => item.valid ? [item] : []) ?? []
  function submit(event: FormEvent) {
    event.preventDefault()
    // The stored list carries `valid` and `digest`, which the server's strict configuration refuses.
    run.mutate(selected.flatMap(name => usable.filter(item => item.name === name)).map(({ name, pipeline, corpus, embedding, params, contract }) => ({ name, pipeline, corpus, embedding, params, contract })))
  }
  const results = run.data?.results ?? []
  const worked = results.flatMap((item, index): { name: string; result: LabResult }[] => item.ok ? [{ name: selected[index] ?? item.result.pipeline, result: item.result }] : [])
  const [, column, item] = /^(\d+)\.(.+)$/.exec(open ?? '') ?? []
  const picked = worked[Number(column)]
  const found = picked && [...picked.result.ranked, ...picked.result.context].find(entry => entry.ref === item)
  return <>
    <Panel title="Compare one question">
      <SnapshotNotice>The question is asked against one recorded state of the code.</SnapshotNotice>
      <form className="form lab-builder" onSubmit={submit}>
        <TextField label="Question" required value={question} onChange={event => { setQuestion(event.target.value); edited() }} />
        <AsyncView query={stored} loading="Loading saved experiments…" errorTitle="The saved experiments could not be read." empty={{ when: () => !usable.length, view: <p>No experiment is saved. <Link to={link('experiments')}>Create one first.</Link></p> }}>{() =>
          <fieldset className="lab-choices"><legend>Experiments, up to {LIMIT}</legend>{usable.map(experiment => { const blocked = reasons(experiment.pipeline); return <div key={experiment.name}>
            <label className="check-line"><input type="checkbox" checked={selected.includes(experiment.name)} disabled={blocked.length > 0 || (!selected.includes(experiment.name) && selected.length >= LIMIT)}
              onChange={event => { setSelected(names => event.target.checked ? [...names, experiment.name] : names.filter(name => name !== experiment.name)); edited() }} />{experiment.name}</label>
            {blocked.length ? <p className="field-hint">Cannot run here. {blocked.join('. ')}.</p> : null}</div> })}</fieldset>}</AsyncView>
        {status.error ? <ErrorNotice error={status.error} title="Which pipelines can run is not known." onRetry={() => { void status.refetch() }} /> : null}
        {run.error ? <ErrorNotice error={run.error} title="The comparison did not run." /> : null}
        <div className="row"><Button type="submit" variant="primary" busy={run.isPending} disabled={!snapshotId || !question.trim() || !selected.length}>Compare</Button>
          <span className="muted">They run one after the other. A missing index is built first, and that counts in the time.</span></div>
      </form>
    </Panel>
    {results.map((entry, index) => entry.ok ? null : <div key={index} className="notice notice-fail" role="alert"><p className="notice-title">{selected[index] ?? entry.pipeline} did not run.</p>
      <p>{visible(entry.error.message === entry.error.code ? 'The server gave no further detail.' : entry.error.message)}</p><CodeList codes={[entry.error.code]} /></div>)}
    {worked.length > 1 ? <RankComparison results={worked} /> : null}
    {worked.length ? <div className="lab-columns">{worked.map(({ name, result }, index) => <ProbeResult key={name} name={name} result={result} open={open} onOpen={ref => show(itemKey(index, ref))} column={index} />)}</div> : null}
    {found ? <ProbeExhibit key={open} id={open!} name={picked.name} item={found} text={picked.result.texts[found.text_sha256]} onClose={close} /> : null}
  </>
}
