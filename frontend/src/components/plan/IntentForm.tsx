import { useRef, useState, type FormEvent } from 'react'
import { useMutation } from '@tanstack/react-query'
import type { Family, Intent, PlanState, Requirement } from '../../api/planning'
import { useProject } from '../../project/context'
import { useDraft } from '../../session/context'
import { Button, ErrorNotice, SelectField, TextArea } from '../../ui'
import { Disclosure } from '../evidence/Codes'
import { FAMILIES } from './planWords'

const lines = (text: string) => [...new Set(text.split('\n').map(item => item.trim()).filter(Boolean))]
const LIMIT = 24

function useRequirements(name: string, initial: Requirement[]): [Requirement[], (items: Requirement[]) => void, () => void] {
  const [text, setText] = useDraft(name, JSON.stringify(initial))
  return [JSON.parse(text || '[]') as Requirement[], items => setText(JSON.stringify(items)), () => setText('')]
}
/** One constraint holds 1,000 characters. Longer text continues in the next one. */
const parts = (text: string) => Array.from({ length: Math.ceil(text.length / 1000) }, (_, index) => text.slice(index * 1000, (index + 1) * 1000))

/**
 * What a plan is for. The text is kept in memory until it is sent, so choosing another snapshot or
 * opening another page does not lose it.
 */
export function IntentForm({ name, previous, extra = '', submitLabel, onSave, onCancel }: {
  /** Names the kept text: one per project for a new plan, one per revision for a change. */
  name: string
  previous?: Intent
  /** A constraint to start with, such as the changes asked for when a Build was declined. */
  extra?: string
  submitLabel: string
  onSave: (intent: Intent, requestId: string) => Promise<PlanState>
  onCancel?: () => void
}) {
  const { snapshotId } = useProject()
  const [objective, setObjective] = useDraft(`${name}/objective`, previous?.objective)
  const [required, setRequired, clearRequired] = useRequirements(`${name}/requirements`, previous?.requirements ?? [])
  const [constraints, setConstraints, clearConstraints] = useRequirements(`${name}/constraints`, [...previous?.constraints ?? [], ...parts(extra).map(text => blank('constraint', text))])
  const [paths, setPaths] = useDraft(`${name}/paths`, previous?.locators.join('\n'))
  const [symbols, setSymbols] = useDraft(`${name}/symbols`, previous?.symbols.join('\n'))
  const [problem, setProblem] = useState('')
  const request = useRef(crypto.randomUUID())
  const save = useMutation({
    mutationFn: (intent: Intent) => onSave(intent, request.current),
    onSuccess: () => { setObjective(''); clearRequired(); clearConstraints(); setPaths(''); setSymbols('') },
  })
  function submit(event: FormEvent) {
    event.preventDefault()
    const kept = (items: Requirement[]) => items.map(item => ({ ...item, text: item.text.trim() })).filter(item => item.text)
    const intent: Intent = { ...previous, objective: objective.trim(), snapshot_id: snapshotId, requirements: kept(required), constraints: kept(constraints), locators: lines(paths), symbols: lines(symbols) }
    if (intent.locators.length > 8 || intent.symbols.length > 8) { setProblem('Name at most 8 files and 8 functions.'); return }
    setProblem('')
    save.mutate(intent)
  }
  // A changed request must not reuse the identifier of the one before it.
  const edited = () => { if (save.error) { request.current = crypto.randomUUID(); save.reset() } }
  return <form className="form plan-intent" onSubmit={submit} onChange={edited}>
    <TextArea label="What should change, and why?" required minLength={5} maxLength={4000} rows={3} value={objective} onChange={event => setObjective(event.target.value)} />
    <Requirements title="Must be true afterwards" one="requirement" items={required} onChange={setRequired} />
    <Requirements title="Limits on how it is done" one="constraint" items={constraints} onChange={setConstraints} />
    <Disclosure label="Start from files or functions you know" open={Boolean(paths || symbols)}>
      <div className="plan-pair"><TextArea label="Files, one per line" evidence rows={2} value={paths} onChange={event => setPaths(event.target.value)} />
        <TextArea label="Functions or classes, one per line" evidence rows={2} value={symbols} onChange={event => setSymbols(event.target.value)} /></div></Disclosure>
    {problem ? <p className="field-error" role="alert">{problem}</p> : null}
    {save.error ? <ErrorNotice error={save.error} title="The plan could not be saved. Your text is still here." /> : null}
    <div className="row"><Button type="submit" variant="primary" busy={save.isPending} disabled={!snapshotId}>{submitLabel}</Button>
      {onCancel ? <Button variant="quiet" onClick={onCancel}>Close</Button> : null}<span className="muted">This stores the text only. Nothing is read or sent yet.</span></div>
  </form>
}

function blank(kind: 'requirement' | 'constraint', text = ''): Requirement {
  return { id: `${kind}-${crypto.randomUUID()}`, text, hard: true, family: 'other' }
}

function Requirements({ title, one, items, onChange }: { title: string; one: 'requirement' | 'constraint'; items: Requirement[]; onChange: (items: Requirement[]) => void }) {
  const set = (id: string, change: Partial<Requirement>) => onChange(items.map(item => item.id === id ? { ...item, ...change } : item))
  return <fieldset className="stack-tight"><legend>{title}</legend>
    {items.map((item, index) => <div key={item.id} className="plan-requirement">
      <TextArea label={`${one === 'requirement' ? 'Requirement' : 'Constraint'} ${index + 1}`} rows={1} maxLength={1000} value={item.text} onChange={event => set(item.id, { text: event.target.value })} />
      <SelectField label="About" value={item.family} onChange={event => set(item.id, { family: event.target.value as Family })}>{FAMILIES.map(([id, label]) => <option key={id} value={id}>{label}</option>)}</SelectField>
      <label className="check-line"><input type="checkbox" checked={item.hard} onChange={event => set(item.id, { hard: event.target.checked })} />Required</label>
      <Button variant="quiet" aria-label={`Remove ${one} ${index + 1}`} onClick={() => onChange(items.filter(current => current.id !== item.id))}>Remove</Button>
    </div>)}
    <div className="row"><Button disabled={items.length >= LIMIT} onClick={() => onChange([...items, blank(one)])}>Add a {one}</Button>{items.length >= LIMIT ? <span className="muted">{LIMIT} is the limit.</span> : null}</div>
  </fieldset>
}
