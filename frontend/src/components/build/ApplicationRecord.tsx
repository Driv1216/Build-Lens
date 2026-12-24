import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { getBuildPart, postBuildPart, type ApplicationRow, type Journal, type OperatorSession, type RecoveryAction, type RecoveryProposal, type Skipped } from '../../api/build'
import { ApiError } from '../../api/http'
import { keys } from '../../api/keys'
import { ApprovalSheet, AsyncView, Button, Panel, Verdict } from '../../ui'
import { phrase, plural, useWrite } from '../operator/paired'
import { Raw, WriteError } from '../operator/parts'
import { runKey } from './useRun'
import { journalWord, skipReason } from './words'

const EFFECTS: Record<string, string> = { create: 'Create', replace: 'Change', delete: 'Delete' }

export function FileChanges({ rows, caption }: { rows: ApplicationRow[]; caption?: string }) {
  if (!rows.length) return <p className="muted">No files.</p>
  return <ul className="file-changes" aria-label={caption}>{rows.map(row => <li key={row.path}><span className="muted">{EFFECTS[row.effect] ?? phrase(row.effect)}</span><code>{row.path}</code></li>)}</ul>
}
function SkippedFiles({ items }: { items: Skipped[] }) {
  return <ul className="file-changes" aria-label="Files left alone">{items.map(item => <li key={item.path}><span className="muted">Skip</span><span><code>{item.path}</code> <span className="muted">{skipReason(item.reason)}</span></span></li>)}</ul>
}

const REASONS: Partial<Record<Journal['status'], string>> = {
  preparing: 'It stopped while the new versions were being staged. No file of your checkout was replaced.',
  accepted: 'It was interrupted. Some files may already be changed.',
  recovery_required: 'It could not be shown that every file was written. Some may be changed and others not.',
  applied_under_quiescence: 'Every file was written, assuming nothing else edited the repository during that time.',
  restored: 'The files this application had changed hold their earlier content again.',
}

/** One application to the checkout: what happened, and how to finish or undo it if it stopped. */
export function ApplicationRecord({ session, run, execution }: { session: OperatorSession; run: string; execution: string }) {
  const { project } = session
  const path = `application/${encodeURIComponent(execution)}`
  const query = useQuery({ queryKey: runKey(project, run, 'application', execution), queryFn: ({ signal }) => getBuildPart<{ state: Journal; recovery_confirmation: string }>(project, run, path, signal) })
  const missing = query.error instanceof ApiError && query.error.code === 'APPLICATION_NOT_FOUND'
  return <Panel title="Application">
    {missing ? <p className="notice">No application was recorded under this ID, so your checkout was not changed by it.</p>
      : <AsyncView query={query} loading="Loading the application record…" errorTitle="The application record could not be read.">
        {value => <Record session={session} run={run} path={path} journal={value.state} confirmation={value.recovery_confirmation} />}</AsyncView>}
  </Panel>
}

function Record({ session, run, path, journal, confirmation }: { session: OperatorSession; run: string; path: string; journal: Journal; confirmation: string }) {
  const { project } = session
  const changed = [runKey(project, run), keys.paired(project, 'builds')]
  const establish = useWrite(() => postBuildPart<Journal>(session, run, `${path}/recover`, { confirmation }), { changed })
  const word = journalWord(journal.status)
  const unfinished = !['applied_under_quiescence', 'restored'].includes(journal.status)
  const last = journal.recoveries?.at(-1)
  const unknown = journal.steps.filter(step => step.established !== true).length
  return <div className="stack">
    <Verdict tone={word.tone} status={word.word} reason={REASONS[journal.status] ?? 'This version of the page does not know this state.'} gaps={unfinished ? Math.max(1, unknown) : 0} />
    <FileChanges rows={journal.proposal.rows} caption="Files of this application" />
    {last && last.skipped.length ? <><p>The last attempt to {last.action === 'complete' ? 'finish' : 'undo'} it left these files alone:</p><SkippedFiles items={last.skipped} /></> : null}
    {establish.data?.build?.code ? <p className="notice notice-warn">The files are in place, but the Build could not be closed: {phrase(establish.data.build.code).toLowerCase()}.</p> : null}
    <WriteError error={establish.error} />
    {unfinished ? <>
      <div className="step-actions"><Button busy={establish.isPending} onClick={() => establish.mutate(undefined)}>Check the files again</Button><span className="muted">Only looks. It changes no file.</span></div>
      <Recovery key={confirmation} session={session} run={run} path={path} changed={changed} /></> : null}
    <p className="muted">Replaced versions are kept in <code>{journal.retained_versions}</code></p>
    <Raw label="Complete application record" value={journal} />
  </div>
}

function Recovery({ session, run, path, changed }: { session: OperatorSession; run: string; path: string; changed: readonly (readonly unknown[])[] }) {
  const [quiet, setQuiet] = useState(false)
  const [open, setOpen] = useState(false)
  const preview = useWrite((action: RecoveryAction) => postBuildPart<RecoveryProposal>(session, run, `${path}/recovery/preview`, { action }), { changed: [], onSuccess: () => setQuiet(false) })
  const recover = useWrite((value: RecoveryProposal) => postBuildPart<Journal>(session, run, `${path}/recovery`, {
    confirmation: value.confirmation, action: value.proposal.action, request: crypto.randomUUID(), quiescent: true,
  }), { changed, onSuccess: () => setOpen(false) })
  const value = preview.data
  const finish = value?.proposal.action === 'complete'
  return <section className="stack" aria-label="Finish or undo">
    <div className="step-actions">
      <Button busy={preview.isPending && preview.variables === 'complete'} onClick={() => preview.mutate('complete')}>Preview finishing it</Button>
      <Button busy={preview.isPending && preview.variables === 'restore'} onClick={() => preview.mutate('restore')}>Preview undoing it</Button>
    </div>
    <WriteError error={preview.error} title="There is nothing to preview." />
    {value ? <>
      <h3>{finish ? 'To finish it' : 'To undo it'}</h3>
      <FileChanges rows={value.proposal.rows} caption="Files that will change" />
      {value.proposal.skipped.length ? <><p className="notice notice-warn">{plural(value.proposal.skipped.length, 'file')} will be left alone, so the application stays unfinished.</p><SkippedFiles items={value.proposal.skipped} /></> : null}
      <label className="check"><input type="checkbox" checked={quiet} onChange={event => setQuiet(event.target.checked)} />My editors and Git commands are stopped until this finishes.</label>
      <Button variant="primary" className="align-start" disabled={!quiet} onClick={() => setOpen(true)}>{finish ? 'Review and finish' : 'Review and undo'}</Button>
    </> : null}
    {open ? null : <WriteError error={recover.error} />}
    <ApprovalSheet request={open && value ? {
      title: finish ? 'Finish this application' : 'Undo this application', digest: value.confirmation,
      effect: <p>{finish ? 'Writes the remaining files into your checkout.' : 'Puts the earlier content back.'} Files someone else changed are not touched.</p>,
      scope: [{ label: 'Files', value: <FileChanges rows={value.proposal.rows} /> },
        { label: 'Left alone', value: value.proposal.skipped.length ? <SkippedFiles items={value.proposal.skipped} /> : 'None' },
        ...(value.proposal.remove_directories.length ? [{ label: 'Folders removed', value: value.proposal.remove_directories.map(item => item.path).join(', ') }] : []),
        { label: 'Condition', value: value.proposal.assumption }],
      notProven: [...(value.proposal.skipped.length ? ['That the skipped files are correct. You need to check them yourself.'] : []), 'That the repository works in this state. Run your own checks afterwards.'],
    } : null} approveLabel={finish ? 'Finish it' : 'Undo it'} busy={recover.isPending} error={recover.error} onClose={() => setOpen(false)} onApprove={() => { if (value) recover.mutate(value) }} />
  </section>
}
