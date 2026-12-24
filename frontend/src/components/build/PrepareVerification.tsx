import { useState, type FormEvent } from 'react'
import { postBuildPart, type BuildObligation, type OperatorSession, type RunView, type VerificationView } from '../../api/build'
import { ApiError } from '../../api/http'
import { useDraft } from '../../session/context'
import { AsyncView, Button, Panel, SelectField, TextArea, TextField } from '../../ui'
import { plural, useWrite } from '../operator/paired'
import { WriteError } from '../operator/parts'
import { compileCheck, compilePolicy, KIND_LABELS, kindsFor, lines, newCheck, probesOf, RECIPE_LABELS, recipesFor, withKind, type CheckForm, type CheckKind, type PolicyForm, type Probe } from './checks'
import { runKey, useObligations } from './useRun'
import { TIERS } from './words'

type Props = { session: OperatorSession; view: RunView; onPrepared: (id: string) => void; onClose: () => void }

export function PrepareVerification(props: Props) {
  const { session, view } = props
  const query = useObligations(session, view.state.grant.run)
  return <Panel title="Prepare a session" actions={<Button variant="quiet" onClick={props.onClose}>Close</Button>}>
    <AsyncView query={query} loading="Loading what must be shown…">{value => value.checkpoint === view.state.checkpoint
      ? <Form {...props} obligations={value.obligations} /> : <p className="muted">The candidate changed. Reading its obligations again…</p>}</AsyncView>
  </Panel>
}

function Form({ session, view, obligations, onPrepared }: Props & { obligations: BuildObligation[] }) {
  const { run, scope } = view.state.grant
  const [checks, setChecks] = useState<CheckForm[]>([])
  const [policy, setPolicy] = useState<PolicyForm[]>([])
  const [paths, setPaths] = useDraft(`verify-paths/${run}`)
  const [impact, setImpact] = useDraft(`verify-impact/${run}`)
  const [advanced, setAdvanced] = useDraft(`verify-json/${run}`)
  const [problem, setProblem] = useState('')
  const prepare = useWrite((body: unknown) => postBuildPart<VerificationView>(session, run, 'verification/prepare', body), {
    changed: [runKey(session.project, run)], onSuccess: result => onPrepared(result.state.id),
  })
  const update = (id: string, change: (check: CheckForm) => CheckForm) => setChecks(items => items.map(item => item.id === id ? change(item) : item))
  const mismatch = prepare.error instanceof ApiError && prepare.error.code === 'VERIFICATION_MATERIAL_IMPACT_REVIEW_REQUIRED'
  const covered = new Set(checks.map(item => item.obligation))
  const missing = obligations.filter(item => item.mandatory && !covered.has(item.id)).length

  function submit(event: FormEvent) {
    event.preventDefault()
    setProblem('')
    let extra: unknown[] = []
    if (advanced.trim()) {
      try {
        const parsed: unknown = JSON.parse(advanced)
        extra = Array.isArray(parsed) ? parsed : [parsed]
      } catch { setProblem('The advanced checks are not valid JSON.'); return }
    }
    if (!checks.length && !extra.length) { setProblem('Add at least one check.'); return }
    const reviewed = lines(paths)
    const resolved = Boolean(impact.trim() || reviewed.length)
    if (resolved && (impact.trim().length < 20 || !reviewed.length)) { setProblem('An impact review needs the changed files and at least 20 characters about what you checked. Leave both empty to skip it.'); return }
    prepare.mutate({
      checks: [...checks.map(compileCheck), ...extra], reviewed_changed_paths: reviewed, impact_review: impact.trim(), material_impact_resolved: resolved,
      ...(policy.length ? { policy: compilePolicy(policy) } : {}),
    })
  }

  return <form className="form" onSubmit={submit}>
    <p>Say what each obligation needs to show. You review and approve the exact checks before anything runs.</p>
    <section aria-label="Obligations" className="stack">
      {obligations.map(item => {
        const mine = checks.filter(check => check.obligation === item.id)
        return <div key={item.id} className="obligation">
          <div><strong>{item.property}</strong> <span className="muted">{item.mandatory ? 'Mandatory' : 'Supplemental'}. Needs {TIERS[item.required_tier]?.toLowerCase() ?? 'evidence'} or stronger.</span></div>
          {item.target && item.target !== item.property ? <p className="muted">On {item.target}{item.setup ? `, given ${item.setup}` : ''}</p> : null}
          {item.expected && item.expected !== item.property ? <p className="muted">Expected: {item.expected}</p> : null}
          {mine.map((check, index) => <CheckFields key={check.id} check={check} obligation={item} number={index + 1} onChange={change => update(check.id, change)}
            onRemove={() => setChecks(items => items.filter(entry => entry.id !== check.id))} />)}
          <Button aria-label={`Add a check for: ${item.property}`} onClick={() => setChecks(items => [...items, newCheck(item)])}>{mine.length ? 'Add another check' : 'Add a check'}</Button>
        </div>
      })}
    </section>
    {missing ? <p className="muted">{plural(missing, 'mandatory obligation')} {missing === 1 ? 'has' : 'have'} no check. The result cannot be &ldquo;Verified&rdquo; while one is missing.</p> : null}

    <section className="stack" aria-label="Repository checks">
      <h3>Repository checks</h3>
      <p className="muted">Existing tests, lint or builds that must still succeed. They are judged by exit status. The sandbox has no package manager, so give an entry point that runs on its own. Without any, the report says they were not executed.</p>
      {policy.map((item, index) => <fieldset key={item.id} className="form-row"><legend className="visually-hidden">Repository check {index + 1}</legend>
        <SelectField label="Kind" value={item.kind} onChange={event => setPolicy(items => items.map(entry => entry.id === item.id ? { ...entry, kind: event.target.value } : entry))}>
          <option value="tests">Tests</option><option value="lint">Lint</option><option value="typecheck">Type check</option><option value="build">Build</option></SelectField>
        <SelectField label="Run as" value={item.recipe} onChange={event => setPolicy(items => items.map(entry => entry.id === item.id ? { ...entry, recipe: event.target.value } : entry))}>
          {recipesFor('exit').map(value => <option key={value} value={value}>{RECIPE_LABELS[value]}</option>)}</SelectField>
        <TextField label="File" evidence required value={item.target} onChange={event => setPolicy(items => items.map(entry => entry.id === item.id ? { ...entry, target: event.target.value } : entry))} />
        <Button variant="quiet" className="align-end" onClick={() => setPolicy(items => items.filter(entry => entry.id !== item.id))}>Remove</Button>
      </fieldset>)}
      <Button className="align-start" onClick={() => setPolicy(items => [...items, { id: crypto.randomUUID(), kind: 'tests', recipe: 'python_script', target: '' }])}>Add a repository check</Button>
    </section>

    <section className="stack" aria-label="Impact review">
      <h3>Impact review</h3>
      <p className="muted">Record that you looked at every changed file and what depends on it. The file list must match the change exactly. Leave both fields empty to skip this; the result then cannot be &ldquo;Verified&rdquo;.</p>
      <TextArea label="Changed files, one per line" evidence rows={3} value={paths} onChange={event => setPaths(event.target.value)}
        hint={`This Build may change ${[...scope.paths, ...scope.directories.map(path => `${path}/`)].slice(0, 6).join(', ') || 'no files'}.`} />
      <TextArea label="What you checked" rows={3} maxLength={4000} value={impact} onChange={event => setImpact(event.target.value)} hint="At least 20 characters." />
    </section>

    <details><summary>Advanced: checks as JSON</summary>
      <TextArea label="Additional checks (JSON list)" evidence rows={6} value={advanced} onChange={event => setAdvanced(event.target.value)} hint="For browser and visual checks, which this form does not build." />
    </details>
    {problem ? <p role="alert" className="field-error">{problem}</p> : null}
    <WriteError error={prepare.error} title={mismatch ? 'The file list does not match the files that changed.' : 'The session was not prepared.'} />
    <Button type="submit" variant="primary" busy={prepare.isPending}>Prepare for review</Button>
  </form>
}

function CheckFields({ check, obligation, number, onChange, onRemove }: {
  check: CheckForm; obligation: BuildObligation; number: number; onChange: (change: (check: CheckForm) => CheckForm) => void; onRemove: () => void
}) {
  const set = (values: Partial<CheckForm>) => onChange(item => ({ ...item, ...values }))
  const probes = probesOf(check)
  const probe = (index: number, values: Partial<Probe>) => onChange(item => ({ ...item, probes: item.probes.map((entry, at) => at === index ? { ...entry, ...values } : entry) }))
  return <fieldset className="check-form"><legend>Check {number}</legend>
    <div className="form-row">
      <SelectField label="What it observes" value={check.kind} onChange={event => { const kind = event.target.value as CheckKind; onChange(item => withKind(item, kind)) }}>
        {kindsFor(obligation).map(kind => <option key={kind} value={kind}>{KIND_LABELS[kind]}</option>)}</SelectField>
      <SelectField label="Run as" value={check.recipe} onChange={event => set({ recipe: event.target.value })}>
        {recipesFor(check.kind).map(value => <option key={value} value={value}>{RECIPE_LABELS[value]}</option>)}</SelectField>
      <TextField label="File" evidence required maxLength={1024} value={check.target} onChange={event => set({ target: event.target.value })} />
      <TextField label="Time limit (seconds)" type="number" min={1} max={1800} required value={check.seconds} onChange={event => set({ seconds: event.target.value })} />
      {probes.length ? <TextField label="Port" type="number" min={1024} max={65535} required value={check.port} onChange={event => set({ port: event.target.value })} /> : null}
    </div>
    {check.kind === 'stdout' ? <>
      <TextArea label="Input" evidence required maxLength={16384} rows={2} value={check.stdin} onChange={event => set({ stdin: event.target.value })} />
      <TextArea label="Exact expected output" evidence maxLength={16384} rows={2} value={check.stdout} onChange={event => set({ stdout: event.target.value })} /></> : null}
    {probes.map((item, index) => <fieldset key={index} className="stack">
      <legend>{probes.length === 1 ? 'Request' : index === 0 ? 'Request before the restart' : 'Request after the restart'}</legend>
      <div className="form-row">
        <SelectField label="Method" value={item.method} onChange={event => probe(index, { method: event.target.value })}>{['GET', 'POST', 'PUT', 'DELETE'].map(value => <option key={value}>{value}</option>)}</SelectField>
        <TextField label="Path" evidence required pattern="/.*" value={item.path} onChange={event => probe(index, { path: event.target.value })} />
        <TextField label="Expected status" type="number" min={100} max={599} required value={item.status} onChange={event => probe(index, { status: event.target.value })} />
      </div>
      {item.method === 'GET' ? null : <TextArea label="Body" evidence rows={2} maxLength={4096} value={item.body} onChange={event => probe(index, { body: event.target.value })} />}
      <TextArea label="Exact expected answer" evidence rows={2} maxLength={4096} value={item.expected} onChange={event => probe(index, { expected: event.target.value })} />
    </fieldset>)}
    <Button variant="quiet" className="align-start" onClick={onRemove}>Remove this check</Button>
  </fieldset>
}
