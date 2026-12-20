import { useState } from 'react'
import { WorkflowPanel } from '../runtime/WorkflowPanel'
import { RuntimeScenarioPanel } from './RuntimeScenarioPanel'
import { buildRequest, type BuildRun, type OperatorSession } from '../../api/build'

type Evidence = { id: string; generation: number; status: string; report: null | { status: string } }
type EvidenceView = { state: Evidence; confirmation: string; recovery_confirmation?: string }
type Preview = { confirmation: string; proposal: { rows: { path: string; effect: string }[]; assumption: string } }
type Journal = { status: string; retained_versions: string }

export function BuildCompletion({ state, session }: { state: BuildRun; session: OperatorSession }) {
  const [spec, setSpec] = useState('{"checks":[],"reviewed_changed_paths":[],"impact_review":"","material_impact_resolved":false}')
  const [evidenceId, setEvidenceId] = useState('')
  const [evidence, setEvidence] = useState<EvidenceView | null>(null)
  const [preview, setPreview] = useState<Preview | null>(null)
  const [quiescent, setQuiescent] = useState(false)
  const [journalId, setJournalId] = useState('')
  const [journal, setJournal] = useState<Journal | null>(null)
  const [recovery, setRecovery] = useState('')
  const [busy, setBusy] = useState(false)
  const [workflowManaged, setWorkflowManaged] = useState(false)
  const [error, setError] = useState('')
  const project = session.project, run = state.grant.run
  async function perform(action: () => Promise<void>) {
    setBusy(true); setError('')
    try { await action() } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Build request failed')
    } finally { setBusy(false) }
  }
  async function readEvidence(id: string) {
    const result = await buildRequest<EvidenceView>(project, run, `verification/${encodeURIComponent(id)}`, session.csrf)
    setEvidence(result); setEvidenceId(result.state.id); setPreview(null); setQuiescent(false)
  }
  async function evidenceAction(action: 'approve' | 'advance' | 'recover') {
    if (!evidence) return
    await buildRequest(project, run, `verification/${evidence.state.id}/${action}`, session.csrf, {
      generation: evidence.state.generation, request: crypto.randomUUID(),
      ...(action === 'approve' ? { confirmation: evidence.confirmation } : {}),
      ...(action === 'recover' ? { confirmation: evidence.recovery_confirmation } : {}),
    })
    await readEvidence(evidence.state.id)
  }
  async function readJournal(id: string) {
    const result = await buildRequest<{ state: Journal; recovery_confirmation: string }>(
      project, run, `application/${encodeURIComponent(id)}`, session.csrf,
    )
    setJournal(result.state); setRecovery(result.recovery_confirmation)
  }
  return <section className="card">
    <h2>Verify and apply</h2>
    {error ? <p role="alert" className="error">{error}</p> : null}
    <RuntimeScenarioPanel key={project + run} state={state} session={session} />
    <p>Review the encoded verification cases, expected results and every changed path before declaring impact complete.</p>
    <label>Verification cases and impact review (JSON)<textarea rows={7} value={spec}
      onChange={event => setSpec(event.target.value)} /></label>
    <button disabled={busy || state.status !== 'ready_for_verification'} onClick={() => void perform(async () => {
      const result = await buildRequest<EvidenceView>(project, run, 'verification/prepare', session.csrf, JSON.parse(spec))
      setEvidence(result); setEvidenceId(result.state.id); setPreview(null); setQuiescent(false)
    })}>Prepare verification for review</button>
    <label>Verification session<input value={evidenceId} maxLength={36}
      onChange={event => { setEvidenceId(event.target.value); setEvidence(null); setPreview(null) }} /></label>
    <button disabled={busy || !evidenceId} onClick={() => void perform(() => readEvidence(evidenceId))}>Open verification</button>
    {evidence ? <>
      <WorkflowPanel project={project} nativeRun={run} revision={state.checkpoint}
        definition="verification_repair" verification={evidence.state.id} operator={session}
        confirmation={evidence.confirmation} onManaged={() => setWorkflowManaged(true)}
        onAdvance={() => { void readEvidence(evidence.state.id).catch(reason => setError(String(reason))) }} />
      <p role="status">Verification: {evidence.state.report?.status ?? evidence.state.status}</p>
      <details><summary>Review exact checks and observations</summary>
        <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(evidence.state, null, 2)}</pre>
      </details>
      {evidence.state.status === 'approval_required' ? <button disabled={busy || workflowManaged}
        onClick={() => void perform(() => evidenceAction('approve'))}>Approve displayed verification</button> : null}
      {evidence.state.status === 'approved' ? <button disabled={busy || workflowManaged}
        onClick={() => void perform(() => evidenceAction('advance'))}>Run next check / finish report</button> : null}
      {evidence.state.status === 'running' ? <button disabled={busy || workflowManaged}
        onClick={() => void perform(() => evidenceAction('recover'))}>Recover interrupted verification</button> : null}
      {evidence.state.report?.status === 'verified' ? <button disabled={busy}
        onClick={() => void perform(async () => {
          setPreview(await buildRequest<Preview>(project, run,
            `application/preview/${evidence.state.id}`, session.csrf)); setQuiescent(false)
        })}>Preview checkout application</button> : null}
    </> : null}
    {preview && evidence ? <>
      <h3>Review and accept checkout changes</h3>
      <ul>{preview.proposal.rows.map(row => <li key={row.path}>{row.effect}: <code>{row.path}</code></li>)}</ul>
      <p>{preview.proposal.assumption}</p>
      <label><input type="checkbox" checked={quiescent} onChange={event => setQuiescent(event.target.checked)} />
        I reviewed this result and paused external editors and Git operations.</label>
      <button disabled={busy || !quiescent} onClick={() => void perform(async () => {
        const current = await buildRequest<BuildRun>(project, run, '', session.csrf)
        const id = crypto.randomUUID(); setJournalId(id)
        try {
          const result = await buildRequest<Journal>(project, run, 'application', session.csrf, {
            generation: current.generation, request: id, confirmation: preview.confirmation,
            verification: evidence.state.id, quiescent,
          }); setJournal(result); setRecovery(''); setPreview(null); setQuiescent(false)
        } catch (reason) { await readJournal(id).catch(() => undefined); throw reason }
      })}>Accept and apply displayed changes</button>
    </> : null}
    <label>Application journal<input value={journalId} maxLength={36}
      onChange={event => { setJournalId(event.target.value); setJournal(null); setRecovery('') }} /></label>
    <button disabled={busy || !journalId} onClick={() => void perform(() => readJournal(journalId))}>Inspect application</button>
    {journal ? <>
      <p role="status">Application: {journal.status.replaceAll('_', ' ')}</p>
      <p>Retained versions: <code>{journal.retained_versions}</code></p>
      {recovery ? <button disabled={busy} onClick={() => void perform(async () => {
        await buildRequest(project, run, `application/${journalId}/recover`, session.csrf, { confirmation: recovery })
        await readJournal(journalId)
      })}>Establish recovery without overwriting files</button> : null}
    </> : null}
  </section>
}
