import { useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router'
import { buildIndex, getLabStatus, listExperiments, saveExperiment, validateConfig, type ExperimentConfig, type LabStatus, type ParamSpec, type StoredExperiment } from '../../api/lab'
import { useProject } from '../../project/context'
import { announce, AsyncView, Button, DataTable, Digest, ErrorNotice, Panel, SelectField, StatusWord, TextField } from '../../ui'
import { CodeList, Disclosure } from '../evidence/Codes'
import { plural, sentence } from '../evidence/format'
import { useAddress } from '../evidence/useExhibit'
import { defaultsFor, initialForm, toConfig, vectorChoices, type FormState } from './experimentForm'
import { labKey } from './labKeys'
import { CORPUS, VECTORS } from './labWords'
import { SnapshotNotice } from './SnapshotNotice'
import { useLabLink } from './useLabLink'

export function ExperimentBuilder() {
  const [params, change] = useAddress()
  const link = useLabLink()
  const status = useQuery({ queryKey: labKey('status'), queryFn: ({ signal }) => getLabStatus(signal) })
  const stored = useQuery({ queryKey: labKey('experiments'), queryFn: ({ signal }) => listExperiments(signal) })
  const name = params.get('experiment')
  const saved = stored.data?.experiments.find((item): item is Extract<StoredExperiment, { valid: true }> => item.name === name && item.valid) ?? null
  return <>
    <Panel title={saved ? `Change ${saved.name}` : 'New experiment'} actions={saved ? <Link to={link('experiments')}>New experiment</Link> : null}>
      <SnapshotNotice>Experiments can be saved now. Building an index needs a snapshot.</SnapshotNotice>
      {name && !saved && stored.data ? <p role="status">The experiment <code>{name}</code> is not stored here, or no longer fits.</p> : null}
      {name && stored.isPending ? null : <AsyncView query={status} loading="Loading the pipelines…" errorTitle="The pipelines could not be read.">{value =>
        <Builder key={saved?.digest ?? 'new'} status={value} saved={saved} names={stored.data?.experiments.map(item => item.name) ?? []} onSaved={experiment => change({ experiment })} />}</AsyncView>}
    </Panel>
    <Panel title="Saved experiments"><AsyncView query={stored} loading="Loading saved experiments…" errorTitle="The saved experiments could not be read.">{({ experiments }) =>
      <DataTable caption="Experiments on this machine" empty="Nothing has been saved yet." rows={experiments} rowKey={item => item.name} selectedKey={saved?.name} columns={[
        { id: 'name', header: 'Name', cell: item => item.valid ? <Link to={link('experiments', { experiment: item.name })}>{item.name}</Link> : item.name, sortValue: item => item.name },
        { id: 'pipeline', header: 'Pipeline', cell: item => item.valid ? <code>{item.pipeline}</code> : <><StatusWord tone="fail">Cannot be used</StatusWord><CodeList codes={[item.error]} /></>, sortValue: item => item.valid ? item.pipeline : null },
        { id: 'reads', header: 'Reads', cell: item => item.valid && item.corpus?.mode ? CORPUS[item.corpus.mode] ?? item.corpus.mode : 'not recorded' },
      ]} />}</AsyncView></Panel>
  </>
}

function Builder({ status, saved, names, onSaved }: { status: LabStatus; saved: ExperimentConfig | null; names: string[]; onSaved: (name: string) => void }) {
  const { projectId, snapshotId, snapshot } = useProject()
  const client = useQueryClient()
  const link = useLabLink()
  const [form, setForm] = useState<FormState | null>(() => initialForm(status, saved))
  const check = useMutation({ mutationFn: validateConfig })
  const save = useMutation({ mutationFn: saveExperiment, onSuccess: async value => { await client.invalidateQueries({ queryKey: labKey('experiments') }); announce(`Saved ${value.name}.`); onSaved(value.name) } })
  const build = useMutation({ mutationFn: (config: ExperimentConfig) => buildIndex(projectId, snapshotId, config), onSuccess: () => client.invalidateQueries({ queryKey: labKey('indexes') }) })
  const pipeline = status.pipelines.find(item => item.id === form?.pipeline)
  if (!form || !pipeline) return <p>The server offers no pipeline.</p>
  const { config, problems } = toConfig(form, pipeline, saved)
  const update = (changes: Partial<FormState>) => { setForm({ ...form, ...changes }); check.reset(); build.reset(); save.reset() }
  const busy = check.isPending || save.isPending || build.isPending
  const send = (event: FormEvent, action: typeof save | typeof check | typeof build) => { event.preventDefault(); if (!problems.length) action.mutate(config) }
  const failed = [[check, 'The configuration was not accepted.'], [save, 'The experiment was not saved.'], [build, 'The index was not built.']] as const
  return <form className="form lab-builder" onSubmit={event => send(event, save)}>
    <div className="lab-fields">
      <SelectField label="Pipeline" className="wide" value={form.pipeline} onChange={event => { const next = status.pipelines.find(item => item.id === event.target.value); if (next) update(defaultsFor(next)) }}>
        {status.pipelines.map(item => <option key={item.id} value={item.id} disabled={!item.available && item.id !== form.pipeline}>{item.label}{item.available ? '' : ' (cannot run here)'}</option>)}</SelectField>
      <TextField label="Name" required evidence pattern="[a-z0-9][a-z0-9._\-]{0,79}" hint="Small letters, digits, dots and dashes." value={form.name} onChange={event => update({ name: event.target.value })} />
      <SelectField label="Reads" value={form.mode} onChange={event => update({ mode: event.target.value, source: vectorChoices(event.target.value).includes(form.source) ? form.source : 'compute' })}>
        {pipeline.corpus_modes.map(value => <option key={value} value={value}>{CORPUS[value] ?? value}</option>)}</SelectField>
      <SelectField label="Embeddings" value={form.source} onChange={event => update({ source: event.target.value })}>{vectorChoices(form.mode).map(value => <option key={value} value={value}>{VECTORS[value]}</option>)}</SelectField>
      {Object.entries(pipeline.params).map(([key, spec]) => <Setting key={key} name={key} spec={spec} value={form.values[key] ?? ''} invalid={problems.includes(key)} onChange={value => update({ values: { ...form.values, [key]: value } })} />)}
    </div>
    {pipeline.available ? null : <div className="gap-note"><p>This pipeline cannot run here.</p><CodeList codes={pipeline.reasons} /></div>}
    {failed.map(([action, title]) => action.error ? <ErrorNotice key={title} error={action.error} title={title} /> : null)}
    {check.data ? <div role="status"><StatusWord tone="ok">The server accepts this configuration.</StatusWord> <Digest value={check.data.digest} label="configuration digest" /></div> : null}
    {save.isSuccess ? <p role="status"><StatusWord tone="ok">Saved.</StatusWord></p> : null}
    {build.data ? <p role="status">{build.data.index_id
      ? <><StatusWord tone="ok">The index is ready.</StatusWord> {typeof build.data.nodes === 'number' ? `${plural(build.data.nodes, 'piece')}. ` : null}<Link to={link('indexes', { index: build.data.index_id })}>Look inside it</Link></>
      : 'This pipeline searches the stored data of the snapshot, so there is no index to build.'}</p> : null}
    <div className="row"><Button type="submit" variant="primary" busy={save.isPending} disabled={busy || problems.length > 0}>{names.includes(form.name) ? `Save over ${form.name}` : 'Save'}</Button>
      <Button busy={check.isPending} disabled={busy || problems.length > 0} onClick={event => send(event, check)}>Check it</Button>
      <Button busy={build.isPending} disabled={busy || problems.length > 0 || !snapshotId || !pipeline.available} onClick={event => send(event, build)}>Build its index</Button>
      {snapshot ? <span className="muted">Builds from snapshot #{snapshot.sequence} on this machine. It can take minutes.</span> : null}</div>
    <Disclosure label="Exact configuration"><pre className="lab-record" tabIndex={0} role="region" aria-label="Exact configuration">{JSON.stringify(config, null, 2)}</pre></Disclosure>
  </form>
}

function Setting({ name, spec, value, invalid, onChange }: { name: string; spec: ParamSpec; value: string | boolean; invalid: boolean; onChange: (value: string | boolean) => void }) {
  const label = sentence(name)
  if (typeof value === 'boolean') return <div className="lab-toggle"><label className="check-line"><input type="checkbox" checked={value} onChange={event => onChange(event.target.checked)} />{label}</label>{spec.help ? <p className="field-hint">{spec.help}</p> : null}</div>
  if (spec.kind === 'choice') return <SelectField label={label} hint={spec.help || undefined} value={value} onChange={event => onChange(event.target.value)}>{spec.choices.map(choice => <option key={choice} value={choice}>{sentence(choice)}</option>)}</SelectField>
  const range = spec.minimum !== null && spec.maximum !== null ? `${spec.minimum} to ${spec.maximum}` : ''
  const list = spec.kind.endsWith('list')
  return <TextField label={label} hint={[spec.help, list ? `Largest first, separated by commas, each ${range}.` : range ? `${range}.` : ''].filter(Boolean).join('. ').replace('..', '.') || undefined}
    inputMode={list ? undefined : 'decimal'} value={value} error={invalid ? `Enter ${list ? 'numbers' : spec.kind === 'int' ? 'a whole number' : 'a number'}${range ? ` from ${range}` : ''}.` : undefined} onChange={event => onChange(event.target.value)} />
}
