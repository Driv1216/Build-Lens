import { useContext, useState, type FormEvent } from 'react'
import { Link } from 'react-router'
import { useQueries } from '@tanstack/react-query'
import { createBuild, previewBuild, type BuildBudget, type GrantRequest, type OperatorSession } from '../../api/build'
import { ApiError } from '../../api/http'
import { keys } from '../../api/keys'
import type { Retained, Strategy } from '../../api/planning'
import { useOpenRecord } from '../../chat/context'
import { pageHref } from '../../routes'
import { SessionContext, useDraft } from '../../session/context'
import { ApprovalSheet, Button, ErrorNotice, Loading, Panel, SelectField, TextArea } from '../../ui'
import { isApproved, strategyReport } from '../knowledge/approvals'
import { useWrite } from '../operator/paired'
import { WriteError } from '../operator/parts'
import { lines } from './checks'
import { grantScope } from './requests'
import { planChangesDraft } from './useRun'

export type PrepareBuildProps = {
  project: string; plan: string; retained: Retained
  /** Opens a plan revision with this text filled in. Without it, the text is shown here to copy. */
  onRequestChanges?: (text: string) => void
}

/**
 * The step from an approved strategy to a Build. Mount it on the Plan page beside one published
 * revision. Creating the Build writes nothing: its write grant is approved on the Build page.
 */
export function PrepareBuild(props: PrepareBuildProps) {
  const shared = useContext(SessionContext)
  const { project, plan, retained } = props
  if (!shared) return null
  const session = shared.state.status === 'paired' && shared.state.session.project === project ? shared.state.session : null
  if (shared.state.status === 'disabled') return null
  return <Panel title="Build from this revision">
    {session ? <Choose key={retained.revision.id} {...props} session={session} />
      : <div className="row"><p>Building needs this browser to be paired with the project.</p><Button onClick={shared.openPairing}>Pair this browser</Button></div>}
    <RequestedChanges key={plan} plan={plan} onUse={props.onRequestChanges} />
  </Panel>
}

/** What the owner asked for when they declined a grant. Kept in memory until used or dismissed. */
function RequestedChanges({ plan, onUse }: { plan: string; onUse?: (text: string) => void }) {
  const [text, setText] = useDraft(planChangesDraft(plan))
  if (!text) return null
  return <div className="notice"><p className="notice-title">Changes you asked for</p><p>{text}</p>
    {onUse ? null : <p className="muted">Revise the plan and include this in its objective or constraints.</p>}
    <div className="row">{onUse ? <Button onClick={() => { onUse(text); setText('') }}>Revise the plan with this</Button> : null}<Button variant="quiet" onClick={() => setText('')}>Dismiss</Button></div></div>
}

function Choose({ session, plan, retained, project, onRequestChanges }: PrepareBuildProps & { session: OperatorSession }) {
  const { revision } = retained
  const legacy = revision.contract === 'plan.v1'
  const reports = useQueries({ queries: legacy ? [] : revision.draft.strategies.map(item => strategyReport(session, plan, revision.id, item.id)) })
  const [chosen, setChosen] = useState('')
  const failed = reports.find(item => item.error)
  if (failed) return <ErrorNotice error={failed.error} title="The approvals of this revision could not be read." onRetry={() => reports.forEach(item => void item.refetch())} />
  if (reports.some(item => !item.data)) return <Loading>Checking which strategies are approved…</Loading>
  const approved = legacy ? (retained.approval === 'approved' ? revision.draft.strategies : []) : revision.draft.strategies.filter((_, index) => isApproved(reports[index].data))
  if (retained.freshness !== 'current') return <p className="muted">The code this plan was made for has changed. Revise the plan before building from it.</p>
  if (!approved.length) return <p className="muted">{legacy ? 'This older revision is not approved. Revise and publish the plan to approve a strategy.' : 'Approve a strategy first. A Build follows exactly one.'}</p>
  const strategy = approved.length === 1 ? approved[0] : approved.find(item => item.id === chosen)
  return <div className="stack">
    {approved.length > 1 ? <SelectField label="Approved strategy" value={chosen} onChange={event => setChosen(event.target.value)}>
      <option value="">Choose one</option>{approved.map(item => <option key={item.id} value={item.id}>{item.title}</option>)}</SelectField> : null}
    {strategy ? <Prepare key={strategy.id} {...{ session, project, plan, retained, strategy, onRequestChanges }} /> : null}
  </div>
}

/** The smaller of the server's two stock budgets. Leaving the budget out asks for the standard one. */
const SMALL: BuildBudget = {
  profile: 'small',
  work: { model_admissions: 6, model_tokens: 40_000, edit_batches: 6, diagnostic_jobs: 5, verification_jobs: 8, active_seconds: 1200, repair_attempts_per_failure: 2, source_bytes: 16 * 1024 ** 2, graph_pages: 32, output_bytes: 1024 ** 2 },
  vm: { vcpus: 2, memory_mib: 2048, writable_disk_mib: 8192 },
}
const EFFECTS = [['replace', 'Change files'], ['create', 'Create files'], ['delete', 'Delete files'], ['rename', 'Rename files']] as const
/** Change targets can also name symbols or concepts; only file-like ones are offered as paths. */
const named = (strategy: Strategy) => [...new Set(strategy.changes.map(item => item.target.split(/[#:]/)[0].trim()).filter(item => /^[\w@.()[\]-][\w@.()[\] /-]*\.\w+$/.test(item)))]

function Prepare({ session, project, plan, retained, strategy, onRequestChanges }: PrepareBuildProps & { session: OperatorSession; strategy: Strategy }) {
  const { revision, digest } = retained
  const [paths, setPaths] = useDraft(`build-paths/${revision.id}/${strategy.id}`, named(strategy).join('\n'))
  const [folders, setFolders] = useDraft(`build-folders/${revision.id}/${strategy.id}`)
  const [locked, setLocked] = useDraft(`build-protected/${revision.id}/${strategy.id}`)
  const [effects, setEffects] = useState<string[]>(['replace', 'create'])
  const [small, setSmall] = useState(false)
  const [problem, setProblem] = useState('')
  const openRecord = useOpenRecord()
  const preview = useWrite((body: GrantRequest) => previewBuild(session, body), { changed: [] })
  const create = useWrite((value: NonNullable<typeof preview.data>) => createBuild(session, value.grant), {
    changed: [keys.paired(project, 'builds')], onSuccess: state => { openRecord('build', state.grant.run, `Build “${strategy.title}”`) },
  })
  const close = () => preview.reset()
  const busy = create.error instanceof ApiError && create.error.code === 'BUILD_PROJECT_BUSY'

  function submit(event: FormEvent) {
    event.preventDefault()
    setProblem('')
    create.reset()
    const scope = { paths: lines(paths), directories: lines(folders).map(item => item.replace(/\/+$/, '')), protected: lines(locked), effects }
    if (!scope.paths.length && !scope.directories.length) { setProblem('Name at least one file or folder.'); return }
    if (!effects.length) { setProblem('Allow at least one kind of edit.'); return }
    preview.mutate({ run: crypto.randomUUID(), plan, revision: revision.id, revision_digest: digest, strategy: strategy.id, scope, ...(small ? { budget: SMALL } : {}) })
  }
  const value = preview.data
  return <form className="form" onSubmit={submit}>
    <p>Implements <strong>{strategy.title}</strong> in a private copy. Say exactly what it may change.</p>
    <TextArea label="Files, one per line" evidence rows={3} value={paths} onChange={event => setPaths(event.target.value)} hint={named(strategy).length ? 'Filled in from the plan. Check it before you continue.' : 'The plan does not name any files.'} />
    <TextArea label="Folders, one per line" evidence rows={2} value={folders} onChange={event => setFolders(event.target.value)} hint="Everything below a folder is allowed. Tests often need one." />
    <TextArea label="Never change, one per line" evidence rows={2} value={locked} onChange={event => setLocked(event.target.value)} hint="Wins over the lists above. CI workflows, Git hooks and similar files are always protected here." />
    <fieldset className="stack"><legend>Edits allowed</legend><div className="row">{EFFECTS.map(([id, label]) => <label key={id} className="check"><input type="checkbox" checked={effects.includes(id)}
      onChange={event => setEffects(items => event.target.checked ? [...items, id] : items.filter(item => item !== id))} />{label}</label>)}</div></fieldset>
    <SelectField label="Budget" value={small ? 'small' : 'standard'} onChange={event => setSmall(event.target.value === 'small')} hint="The exact limits are shown before you confirm. They can be raised later.">
      <option value="standard">Standard</option><option value="small">Small</option></SelectField>
    {problem ? <p role="alert" className="field-error">{problem}</p> : null}
    <WriteError error={preview.error} title="The Build could not be prepared. Nothing was created." />
    <Button type="submit" disabled={create.isPending} busy={preview.isPending}>Prepare a Build</Button>
    <ApprovalSheet request={value ? {
      title: 'Create this Build', digest: value.digest, scope: grantScope(value.grant),
      effect: <p>Copies the repository as it is now and records the Build with the limits below. Editing starts only after you approve its write grant on the Build page.</p>,
      notProven: ['That the change will be correct. Verification is separate and needs its own approval.', 'That these are all the files the change needs. An edit outside them is refused.'],
    } : null} approveLabel="Create the Build" busy={create.isPending} error={create.error} onClose={close} onApprove={digest => { if (value && digest === value.digest) create.mutate(value) }}
      onRequestChanges={onRequestChanges ? text => { close(); onRequestChanges(text) } : undefined} />
    {busy ? <p className="notice notice-warn">This project already has an unfinished Build. <Link to={pageHref(project, 'build')}>Finish or cancel it first</Link>.</p> : null}
  </form>
}
