import { useRef, useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { startInvestigation, type Investigation, type InvestigationIntent } from '../../api/investigations'
import { listSnapshots } from '../../api/jobs'
import { keys } from '../../api/keys'
import { useProject } from '../../project/context'
import { useDraft } from '../../session/context'
import { Button, ErrorNotice, SelectField, TextArea, snapshotRevision } from '../../ui'
import { Disclosure } from '../evidence/Codes'
import { when } from '../evidence/format'
import { runKey, runsKey } from './runKeys'
import { PROFILES } from './words'

const lines = (value: string) => [...new Set(value.split('\n').map(item => item.trim()).filter(Boolean))]

export function StartForm({ locator, onStarted }: { locator: string; onStarted: (state: Investigation) => void }) {
  const { projectId, snapshotId, snapshot } = useProject()
  const client = useQueryClient()
  const [question, setQuestion] = useDraft(`investigate-question/${projectId}`)
  const [paths, setPaths] = useDraft(`investigate-paths/${projectId}`, locator)
  const [names, setNames] = useDraft(`investigate-names/${projectId}`)
  const [baseline, setBaseline] = useState('')
  const [profile, setProfile] = useState<InvestigationIntent['profile']>('local')
  const [model, setModel] = useState(false)
  const [problem, setProblem] = useState('')
  const request = useRef(crypto.randomUUID())
  const list = useQuery({ queryKey: [...keys.snapshotList(projectId), 'compare'], queryFn: ({ signal }) => listSnapshots(projectId, null, signal) })
  const start = useMutation({
    mutationFn: (intent: InvestigationIntent) => startInvestigation(projectId, intent, request.current),
    onSuccess: state => {
      setQuestion(''); setPaths(''); setNames('')
      client.setQueryData(runKey(projectId, state.id), state)
      void client.invalidateQueries({ queryKey: runsKey(projectId), exact: true })
      onStarted(state)
    },
  })
  const others = list.data?.items.filter(item => item.id !== snapshotId) ?? []
  const chosen = PROFILES.find(item => item.id === profile)!
  function submit(event: FormEvent) {
    event.preventDefault()
    const intent: InvestigationIntent = { question: question.trim(), snapshot_id: snapshotId, baseline_id: others.some(item => item.id === baseline) ? baseline : null,
      locators: lines(paths), identifiers: lines(names), profile, model_opt_in: profile !== 'local' && model }
    if (intent.locators.length > 16 || intent.identifiers.length > 12) { setProblem('Name at most 16 files and 12 functions.'); return }
    setProblem('')
    start.mutate(intent)
  }
  const edited = () => { if (start.error) { request.current = crypto.randomUUID(); start.reset() } }
  return <form className="form investigate-form" onSubmit={submit} onChange={edited}>
    <TextArea label="What do you see, or want to know?" required minLength={3} maxLength={4096} rows={3} value={question} onChange={event => setQuestion(event.target.value)} />
    <div className="investigate-fields">
      <SelectField label="How much work" value={profile} hint={chosen.text} onChange={event => setProfile(event.target.value as InvestigationIntent['profile'])}>{PROFILES.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}</SelectField>
      <SelectField label="It used to work in" value={baseline} disabled={!others.length} hint={others.length ? 'Compares the two snapshots.' : list.error ? 'The snapshots could not be read.' : 'This project has no other snapshot.'} onChange={event => setBaseline(event.target.value)}>
        <option value="">Not known</option>{others.map(item => <option key={item.id} value={item.id}>#{item.sequence} · {when(item.scan_completed_at)} · {snapshotRevision(item)}</option>)}</SelectField>
    </div>
    {profile !== 'local' ? <label className="check-line"><input type="checkbox" checked={model} onChange={event => setModel(event.target.checked)} />A model may be asked. You see and approve each request before it is sent.</label> : null}
    <Disclosure label="Start from files or names you know" open={Boolean(paths || names)}><div className="investigate-fields">
      <TextArea label="Files, one per line" evidence rows={2} value={paths} onChange={event => setPaths(event.target.value)} />
      <TextArea label="Functions or other names, one per line" evidence rows={2} value={names} onChange={event => setNames(event.target.value)} /></div></Disclosure>
    {problem ? <p className="field-error" role="alert">{problem}</p> : null}
    {start.error ? <ErrorNotice error={start.error} title="The investigation could not be started. Your text is still here." /> : null}
    <div className="row"><Button type="submit" variant="primary" busy={start.isPending} disabled={!snapshotId}>Investigate</Button><span className="muted">Reads snapshot #{snapshot?.sequence ?? '…'}. It does not run or change your code.</span></div>
  </form>
}
