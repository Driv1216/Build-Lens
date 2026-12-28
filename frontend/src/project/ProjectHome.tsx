import { useState } from 'react'
import { Link } from 'react-router'
import { errorMessage } from '../api/http'
import { PipelineDialog } from '../jobs/PipelineDialog'
import { WAITING } from '../jobs/words'
import { pageHref, type PageId } from '../routes'
import { Page } from '../shell/Page'
import { Button, EmptyState, ErrorNotice, Loading, Panel, StatusWord, snapshotRevision, snapshotSummary, type Tone } from '../ui'
import { useProject } from './context'
import { STAGES, type Readiness, type Stage, type StageId } from './readiness'
import { useReadiness, useRunStage, useStageRuns, type StageFailure } from './stages'
import './project.css'

const time = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' })

/** Where a finished stage can be read. */
const OPENS: Partial<Record<StageId, { page: PageId; label: string; query?: Record<string, string> }>> = {
  snapshot: { page: 'snapshot', label: 'Open record' },
  structure: { page: 'snapshot', label: 'Open record', query: { tab: 'structure' } },
  processing: { page: 'snapshot', label: 'Open record', query: { tab: 'content' } },
  catalog: { page: 'explore', label: 'Browse code' },
  architecture: { page: 'architecture', label: 'Open code map' },
  flow: { page: 'flows', label: 'Open flows' },
  embeddings: { page: 'search', label: 'Open search' },
}

/** What is known about this project's latest snapshot, and the one thing worth doing next. */
export default function ProjectHome() {
  const scope = useProject()
  const { projectId, project, snapshot, status } = scope
  const live = useReadiness(projectId, scope.snapshotId, status === 'none' ? null : snapshot ?? undefined)
  const run = useRunStage(projectId, scope.adopt)
  const { failures } = useStageRuns(projectId, scope.snapshotId)
  const [pipeline, setPipeline] = useState(false)
  const start = (stage: StageId) => run.mutate({ stage, snapshot: scope.snapshotId })
  const ledger = live.ledger
  const busy = live.stages.some(stage => stage.state === 'running')
  const jobs = ledger?.jobs_enabled ?? false

  if (project === null && scope.projects.length > 0) {
    return <Page title="Project not found"><EmptyState title="No project with this ID is registered here."
      action={<Link to="/">See all projects</Link>}><p>It may belong to another BuildLens database.</p></EmptyState></Page>
  }
  return <Page title="Setup" description={project ? <>What BuildLens has read of <code>{project.root_path}</code>, and what comes next.</> : null}
    actions={ledger && !scope.pinned && status === 'ready' ? <Button onClick={() => setPipeline(true)}>Check for changes</Button> : null}>
    {status === 'error' ? <ErrorNotice title="The snapshot could not be read." error={scope.error} onRetry={scope.retry} /> : null}
    {status === 'loading' ? <Loading>Loading the latest snapshot…</Loading> : null}
    {status === 'ready' || status === 'none' ? <>
      <NextAction live={live} project={projectId} pinned={scope.pinned} onStage={start} onPipeline={jobs && !scope.pinned ? () => setPipeline(true) : null} />
      {failures.map(failure => <StageError key={failure.stage} failure={failure} onRetry={() => start(failure.stage)} />)}
      {live.errors.length ? <ErrorNotice title={`Not loaded: ${live.errors.map(item => STAGES[item.stage].label).join(', ')}.`} error={live.errors[0].error} onRetry={live.refetch} /> : null}
      <Panel title="What is ready" actions={snapshot ? <span className="muted">Snapshot #{snapshot.sequence}, taken {time.format(new Date(snapshot.scan_completed_at))}, {snapshotRevision(snapshotSummary(snapshot))}</span> : null}>
        <ol className="ledger">{live.stages.map(stage => <LedgerRow key={stage.id} stage={stage} project={projectId}
          snapshot={scope.pinned ? scope.snapshotId : undefined} recommended={!busy && stage.id === live.next} onRun={() => start(stage.id)} />)}</ol>
      </Panel>
    </> : null}
    <PipelineDialog project={projectId} open={pipeline} jobsEnabled={jobs} onClose={() => setPipeline(false)} />
  </Page>
}

function NextAction({ live, project, pinned, onStage, onPipeline }: {
  live: Readiness; project: string; pinned: boolean; onStage: (stage: StageId) => void; onPipeline: (() => void) | null
}) {
  const running = live.stages.filter(stage => stage.state === 'running')
  if (running.length) {
    const waiting = running.find(stage => stage.waitingReason === 'no_worker')
    return <section className="next" aria-label="Next step"><p className="next-title">{running.map(stage => STAGES[stage.id].doing).join(', ')}…</p>
      <p className="muted">{waiting ? <>No worker is running, so queued jobs wait. In a terminal: <code>buildlens worker</code></> : 'You can leave this page. The result appears here.'}</p></section>
  }
  if (!live.settled && !live.next) return <section className="next" aria-label="Next step"><Loading>Reading what is ready…</Loading></section>
  if (!live.next || live.next === 'embeddings') {
    return <section className="next" aria-label="Next step"><p className="next-title">Everything needed is ready.</p>
      <div className="row"><Link className="next-link" to={pageHref(project, 'home')}>Start a task</Link>
        {live.next ? <Button onClick={() => onStage('embeddings')}>Prepare embeddings (optional)</Button> : null}</div></section>
  }
  const stage = STAGES[live.next]
  const pending = live.stages.filter(item => !['ready', 'optional'].includes(item.state) && item.id !== 'embeddings').length
  return <section className="next" aria-label="Next step">
    <p className="next-title">Next: {stage.action.charAt(0).toLowerCase() + stage.action.slice(1)}.</p>
    <p className="muted">{stage.why}</p>
    <div className="row">
      {onPipeline && pending > 1 ? <><Button variant="primary" onClick={onPipeline}>Run the pipeline</Button>
        <Button onClick={() => onStage(live.next!)}>Only {stage.action.charAt(0).toLowerCase() + stage.action.slice(1)}</Button></>
        : <Button variant="primary" onClick={() => onStage(live.next!)}>{stage.action}</Button>}
      {pinned ? <span className="muted">Applies to the pinned snapshot.</span> : null}
    </div>
  </section>
}

const WORDS: Record<Stage['state'], { word: string; tone: Tone }> = {
  ready: { word: 'Ready', tone: 'ok' }, stale: { word: 'Stale', tone: 'warn' }, missing: { word: 'Not built', tone: 'none' },
  running: { word: 'Running', tone: 'none' }, blocked: { word: 'Waiting', tone: 'none' }, failed: { word: 'Failed', tone: 'fail' },
  optional: { word: 'Optional', tone: 'none' }, unknown: { word: 'Loading…', tone: 'none' },
}

function LedgerRow({ stage, project, snapshot, recommended, onRun }: { stage: Stage; project: string; snapshot?: string; recommended: boolean; onRun: () => void }) {
  const { word, tone } = WORDS[stage.state]
  const text = STAGES[stage.id]
  const opens = stage.state === 'ready' || stage.state === 'stale' ? OPENS[stage.id] : undefined
  const canRun = !recommended && ['stale', 'missing', 'failed'].includes(stage.state)
  return <li className={`margin-row ledger-row ledger-${tone}`} aria-label={text.label}>
    <div className="margin"><StatusWord tone={tone}>{stage.id === 'snapshot' && stage.state === 'missing' ? 'None' : word}</StatusWord></div>
    <div className="ledger-body">
      <div><strong>{text.label}</strong> <span className="muted numeric">{detailText(stage)}</span>
        {stage.reasons.length ? <p className="muted">{stage.reasons.join('. ')}.</p> : null}</div>
      <div className="row ledger-actions">
        {opens ? <Link to={pageHref(project, opens.page, { ...opens.query, snapshot })}>{opens.label}</Link> : null}
        {canRun ? <Button onClick={onRun}>{text.action}</Button> : null}
        {stage.id === 'snapshot' && stage.state === 'ready' ? <Button variant="quiet" onClick={onRun}>Take a new snapshot</Button> : null}
      </div>
    </div>
  </li>
}

function detailText(stage: Stage): string {
  if (stage.state === 'running') return stage.waitingReason ? WAITING[stage.waitingReason] : `${STAGES[stage.id].doing}…`
  if (stage.state === 'blocked') {
    const names = stage.waitingFor.map(id => STAGES[id].label.toLowerCase())
    return names.length ? `Waiting for ${names.join(' and ')}` : stage.detail
  }
  if (stage.state === 'missing' && stage.detail === 'Not built') return ''
  return stage.completedAt ? `${stage.detail}, ${time.format(new Date(stage.completedAt))}` : stage.detail
}

function StageError({ failure, onRetry }: { failure: StageFailure; onRetry: () => void }) {
  const label = STAGES[failure.stage].label
  if (failure.outcomeUnknown) {
    return <div className="notice notice-warn" role="alert"><p className="notice-title">{label}: outcome unknown</p>
      <p>The connection was lost before the server answered. The work may have finished. The readiness list shows its current state.</p></div>
  }
  return <ErrorNotice title={`${label} did not finish. ${failure.stage === 'snapshot' ? '' : 'Earlier results are unchanged.'}`.trim()} error={failure.error instanceof Error ? failure.error : new Error(errorMessage(failure.error))} onRetry={onRetry} />
}
