import { useState, type FormEvent, type ReactNode } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { listSnapshots } from '../../api/jobs'
import { interpretImpact, type ImpactInput, type ImpactOperation, type ImpactSelection } from '../../api/impact'
import { keys } from '../../api/keys'
import { listEntities } from '../../api/semantic'
import { useProject } from '../../project/context'
import { useDraft } from '../../session/context'
import { AsyncView, Button, ErrorNotice, SelectField, TextArea, TextField, snapshotRevision } from '../../ui'
import { CodeList, Disclosure } from '../evidence/Codes'
import { plural, when } from '../evidence/format'
import { ReadView } from '../evidence/ReadView'
import { visible } from '../evidence/visible'
import { isApiField, isBoolean, isRename, OPERATIONS, operationText, spec, toOperation, type OperationFields, type OperationKind } from './operations'

const lines = (value: string) => [...new Set(value.split('\n').map(item => item.trim()).filter(Boolean))]
const submit = (run: () => void) => (event: FormEvent) => { event.preventDefault(); run() }
const RUN = 'Analyse this change'
const NOTHING_CHANGES = 'No file is changed. The result holds only if the change is made exactly like this.'

function Run({ busy, onCancel, label = RUN, disabled, note }: { busy: boolean; onCancel: () => void; label?: string; disabled?: boolean; note?: ReactNode }) {
  return <div className="row"><Button type="submit" variant="primary" busy={busy} disabled={disabled}>{label}</Button>
    {busy ? <Button variant="quiet" onClick={onCancel}>Cancel</Button> : null}{note ? <span className="muted">{note}</span> : null}</div>
}

type Runner = { busy: boolean; onRun: (input: ImpactInput) => void; onCancel: () => void }

/** Choosing something is enough: the analysis is a read, so the choice lives in the address. */
export function EntityForm({ entity, onChoose }: { entity: string; onChoose: (key: string) => void }) {
  const { projectId, snapshotId } = useProject()
  const [text, setText] = useState('')
  const [key, setKey] = useState('')
  const [q, setQ] = useState('')
  const found = useQuery({ queryKey: keys.entities(projectId, snapshotId, { q }), enabled: Boolean(q), queryFn: ({ signal }) => listEntities(projectId, snapshotId, { q }, 0, signal) })
  return <div className="stack">
    <form className="search-line impact-find" role="search" onSubmit={submit(() => setQ(text.trim()))}>
      <TextField label="Find by name or path" value={text} maxLength={200} onChange={event => setText(event.target.value)} /><Button type="submit" disabled={!text.trim()}>Find</Button></form>
    {q ? <ReadView query={found} loading="Looking for it…" errorTitle="The entities could not be read.">{value => value.items.length ? <>
      <p className="muted" role="status">{plural(value.total, 'match', 'matches')} for “{q}”.{value.total > value.items.length ? ` The first ${value.items.length} are listed.` : ''}</p>
      <ul className="pick-list impact-matches" tabIndex={0} aria-label="Matches">{value.items.map(item => <li key={item.entity_key}><button type="button" className="pick" aria-current={item.entity_key === entity ? 'true' : undefined} onClick={() => onChoose(item.entity_key)}>
        <span>{item.kind === 'file' ? 'Whole file' : visible(item.name)}</span><span className="pick-kind">{visible(item.locator)}</span></button></li>)}</ul></>
      : <p>Nothing in the catalog matches “{q}”.</p>}</ReadView> : null}
    <Disclosure label="Use a key"><form className="search-line impact-find" onSubmit={submit(() => onChoose(key.trim()))}>
      <TextField label="Entity or flow key" evidence value={key} onChange={event => setKey(event.target.value)} /><Button type="submit" disabled={!key.trim()}>Use this key</Button></form></Disclosure>
  </div>
}

const YES_NO = <><option value="">Choose</option><option value="true">True</option><option value="false">False</option></>

export function OperationForm({ fields, onFields, locator, onLocator, before, busy, onRun, onCancel }: Runner & {
  fields: OperationFields; onFields: (value: OperationFields) => void
  locator: string; onLocator: (value: string) => void; before: ImpactSelection
}) {
  const { kind, value, valueType } = fields
  const set = (change: Partial<OperationFields>) => onFields({ ...fields, ...change })
  const { target, member } = spec(kind)
  return <form className="stack" onSubmit={submit(() => onRun({ mode: 'hypothesis', before, locators: [locator.trim()], operations: [toOperation(fields)], confirm: true }))}>
    <div className="impact-fields">
      <SelectField label="Kind of change" value={kind} onChange={event => set({ kind: event.target.value as OperationKind, value: '' })}>
        {OPERATIONS.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}</SelectField>
      <TextField label="File" evidence required value={locator} placeholder="app/orders/service.py" onChange={event => onLocator(event.target.value)} />
      <TextField label={target} evidence required value={fields.target} onChange={event => set({ target: event.target.value })} />
      {member ? <TextField label={member} evidence required value={fields.member} onChange={event => set({ member: event.target.value })} /> : null}
      {isRename(kind) ? <TextField label="New name" evidence required value={fields.newName} onChange={event => set({ newName: event.target.value })} /> : null}
      {isApiField(kind) ? <SelectField label="Part of the API" value={fields.family} onChange={event => set({ family: event.target.value as OperationFields['family'] })}>
        <option value="query">Query</option><option value="body">Request body</option><option value="response">Response</option></SelectField> : null}
      {kind === 'set_database_constraint' ? <SelectField label="Constraint" value={fields.constraint} onChange={event => set({ constraint: event.target.value as OperationFields['constraint'] })}>
        <option value="nullable">Nullable</option><option value="unique">Unique</option><option value="primary_key">Primary key</option></SelectField> : null}
      {kind === 'set_integer_threshold' ? <TextField label="New number" required type="number" step="1" value={value} onChange={event => set({ value: event.target.value })} /> : null}
      {isBoolean(kind) ? <SelectField label="New value" required value={value} onChange={event => set({ value: event.target.value })}>{YES_NO}</SelectField> : null}
      {kind === 'set_endpoint_path' ? <TextField label="New path" evidence required value={value} onChange={event => set({ value: event.target.value })} /> : null}
      {kind === 'set_endpoint_method' ? <SelectField label="New method" required value={value} onChange={event => set({ value: event.target.value })}>
        <option value="">Choose</option>{['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'].map(item => <option key={item}>{item}</option>)}</SelectField> : null}
      {kind === 'set_configuration_default' ? <>
        <SelectField label="Type of the default" value={valueType} onChange={event => set({ valueType: event.target.value as OperationFields['valueType'], value: '' })}>
          <option value="string">Text</option><option value="integer">Whole number</option><option value="boolean">True or false</option><option value="null">No value</option></SelectField>
        {valueType === 'boolean' ? <SelectField label="New default" required value={value} onChange={event => set({ value: event.target.value })}>{YES_NO}</SelectField>
          : valueType === 'null' ? null : <TextField label="New default" required={valueType === 'integer'} type={valueType === 'integer' ? 'number' : 'text'} step={valueType === 'integer' ? '1' : undefined} value={value} onChange={event => set({ value: event.target.value })} />}
      </> : null}
    </div>
    <Run busy={busy} onCancel={onCancel} note={NOTHING_CHANGES} />
  </form>
}

/** A fixed grammar turns one sentence into one change. The reading is shown before it is used. */
export function SentenceForm({ before, busy, onRun, onCancel }: Runner & { before: ImpactSelection }) {
  const { projectId } = useProject()
  const [text, setText] = useDraft(`impact-sentence:${projectId}`)
  const [target, setTarget] = useState('')
  const reading = useMutation({
    mutationFn: () => interpretImpact(projectId, before, text.trim()),
    onSuccess: value => setTarget(value.targets.length === 1 ? value.targets[0].locator : ''),
  })
  const value = reading.data
  return <div className="stack">
    <form className="stack" onSubmit={submit(() => reading.mutate())}>
      <TextField label="Describe one change" value={text} required maxLength={2048} placeholder="Require parameter notify in create_order"
        hint="Fixed rules read the sentence, not a model." onChange={event => { setText(event.target.value); reading.reset() }} />
      {value?.candidate ? null : <div className="row"><Button type="submit" busy={reading.isPending} disabled={!text.trim()}>Read it</Button></div>}
    </form>
    <Disclosure label="Sentences that are understood"><ul>
      <li><code>Require parameter NAME in FUNCTION</code></li><li><code>Remove parameter NAME from FUNCTION</code></li>
      <li><code>Remove return field NAME from FUNCTION</code></li><li><code>Set return field NAME in FUNCTION to true</code></li>
      <li><code>Set threshold in FUNCTION to 10</code></li></ul></Disclosure>
    {reading.error ? <ErrorNotice error={reading.error} title="The sentence could not be read." /> : null}
    {value ? <section className="stack" aria-label="How the sentence was read">
      {value.unknowns.length ? <div className="notice notice-warn"><p className="notice-title">{value.candidate ? 'Read, but not placed.' : 'Not understood.'}</p><CodeList codes={value.unknowns} /></div> : null}
      {value.candidate ? <Reading operation={value.candidate} targets={value.targets} target={target} onTarget={setTarget} busy={busy} onCancel={onCancel}
        onRun={() => onRun({ mode: 'hypothesis', before, locators: [target], operations: [value.candidate!], confirm: true })} /> : null}
    </section> : null}
  </div>
}

function Reading({ operation, targets, target, onTarget, busy, onRun, onCancel }: {
  operation: ImpactOperation; targets: { key: string; locator: string; line: number | null }[]
  target: string; onTarget: (value: string) => void; busy: boolean; onRun: () => void; onCancel: () => void
}) {
  return <form className="stack" onSubmit={submit(onRun)}>
    <p>Read as <strong>{visible(operationText(operation))}</strong>.</p>
    {targets.length ? <fieldset className="stack-tight"><legend>Where it is declared</legend>{targets.map(item => <label key={item.key} className="check-line">
      <input type="radio" name="impact-target" required checked={target === item.locator} onChange={() => onTarget(item.locator)} /><span><code>{visible(item.locator)}</code>{item.line ? <span className="muted"> line {item.line}</span> : null}</span></label>)}</fieldset> : null}
    {targets.length ? <Run busy={busy} onCancel={onCancel} disabled={!target} label="Yes, analyse this change" note={NOTHING_CHANGES} /> : null}
  </form>
}

export function PatchForm({ before, busy, onRun, onCancel }: Runner & { before: ImpactSelection }) {
  const { projectId } = useProject()
  const [patch, setPatch] = useDraft(`impact-patch:${projectId}`)
  return <form className="stack" onSubmit={submit(() => onRun({ mode: 'patch', before, patch }))}>
    <TextArea label="Unified diff" evidence required rows={10} value={patch} hint="The output of git diff. It must fit the files of this snapshot." onChange={event => setPatch(event.target.value)} />
    <Run busy={busy} onCancel={onCancel} label="Analyse this patch" note="The patch is applied to a copy in memory. No file is changed." />
  </form>
}

export type CompareFields = { other: string; files: string; rules: string }

export function CompareForm({ fields, onFields, flowRun, busy, onRun, onCancel }: Runner & { fields: CompareFields; onFields: (value: CompareFields) => void; flowRun: string }) {
  const { projectId, snapshotId, snapshot } = useProject()
  const list = useQuery({ queryKey: [...keys.snapshotList(projectId), 'compare'], queryFn: ({ signal }) => listSnapshots(projectId, null, signal) })
  const set = (change: Partial<CompareFields>) => onFields({ ...fields, ...change })
  const files = lines(fields.files)
  const missing = Boolean(fields.rules) && (!files.length || files.length > 16)
  return <AsyncView query={list} loading="Loading snapshots…" errorTitle="The snapshots could not be read.">{value => {
    const others = value.items.filter(item => item.id !== snapshotId)
    if (!others.length) return <p>This project has one snapshot. A comparison needs two.</p>
    const other = others.find(item => item.id === fields.other)
    const earlier = Boolean(other && snapshot && other.sequence < snapshot.sequence)
    const selected: ImpactSelection = { snapshot_id: snapshotId, ...(flowRun ? { flow_run_id: flowRun } : {}) }
    return <form className="stack" onSubmit={submit(() => onRun({ mode: 'snapshots',
      before: earlier ? { snapshot_id: other!.id } : selected, after: earlier ? selected : { snapshot_id: other!.id }, locators: files,
      ...(fields.rules ? { architecture_rule_version: Number(fields.rules) } : {}) }))}>
      <SelectField label={`Compare snapshot #${snapshot?.sequence ?? ''} with`} className="impact-other" required value={other?.id ?? ''} onChange={event => set({ other: event.target.value })}>
        <option value="">Choose a snapshot</option>{others.map(item => <option key={item.id} value={item.id}>#{item.sequence} · {when(item.scan_completed_at)} · {snapshotRevision(item)}</option>)}</SelectField>
      <TextArea label="Only these files" evidence rows={2} value={fields.files} hint="One path on each line. Leave it empty to compare every file, up to the limit." onChange={event => set({ files: event.target.value })}
        error={missing ? 'A comparison of architecture rules needs 1 to 16 files.' : undefined} />
      <Disclosure label="Compare an architecture rule set too" open={Boolean(fields.rules)}><TextField label="Architecture rule version" type="number" min="1" max="2147483647" step="1" value={fields.rules} onChange={event => set({ rules: event.target.value })} /></Disclosure>
      <Run busy={busy} onCancel={onCancel} label="Compare" disabled={!other || missing} note={other ? `From #${earlier ? other.sequence : snapshot?.sequence} to #${earlier ? snapshot?.sequence : other.sequence}.` : undefined} />
    </form>
  }}</AsyncView>
}
