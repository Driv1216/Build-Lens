import { useEffect, useRef } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { planPipeline, runPipeline, type PipelinePlan } from '../api/jobs'
import { keys } from '../api/keys'
import { STAGES, reasonText } from '../project/readiness'
import { announce, Button, DataTable, Dialog, Digest, ErrorNotice, Loading, StatusWord } from '../ui'

const count = (value: number, noun: string) => `${value.toLocaleString()} ${noun}${value === 1 ? '' : 's'}`

/** What the repository read found, including what it could not compare. */
function repositoryText({ repository, snapshot }: PipelinePlan): string {
  if (!repository) return snapshot === 'new' ? 'A new snapshot will be taken.' : 'The repository was not compared with the snapshot.'
  const uncompared = repository.uncompared ? ` ${count(repository.uncompared, 'file')} could not be compared.` : ''
  if (repository.unchanged) return `The repository matches the latest snapshot.${uncompared}`
  const parts = [repository.added && `${repository.added} added`, repository.changed && `${repository.changed} changed`, repository.removed && `${repository.removed} removed`].filter(Boolean)
  return `The repository differs from the latest snapshot${parts.length ? `: ${parts.join(', ')}` : ''}.${uncompared}`
}

/**
 * Plan first, then confirm that exact plan. The request ID belongs to the plan, so sending again
 * after a lost response returns the same jobs instead of starting new ones.
 */
export function PipelineDialog({ project, open, onClose, jobsEnabled }: { project: string; open: boolean; onClose: () => void; jobsEnabled: boolean }) {
  return <Dialog open={open} title="Bring this project up to date" onClose={onClose}>
    <PlanSheet project={project} onClose={onClose} jobsEnabled={jobsEnabled} />
  </Dialog>
}

function PlanSheet({ project, onClose, jobsEnabled }: { project: string; onClose: () => void; jobsEnabled: boolean }) {
  const client = useQueryClient()
  const request = useRef('')
  const plan = useMutation({
    mutationFn: (include: boolean) => planPipeline(project, { snapshot: 'auto', include_embeddings: include }),
    onSuccess: () => { request.current = crypto.randomUUID() },
  })
  const run = useMutation({
    mutationFn: (value: PipelinePlan) => runPipeline(project, request.current, value),
    onSuccess: async ({ jobs }) => {
      announce(`${count(jobs.length, 'job')} started.`)
      onClose()
      await Promise.all([client.invalidateQueries({ queryKey: keys.jobs(project) }), client.invalidateQueries({ queryKey: keys.ledger(project) })])
    },
  })
  const start = plan.mutate
  useEffect(() => { start(false) }, [start])
  const value = plan.data
  const stale = run.error !== null
  return <>
    {plan.isPending && !value ? <Loading>Reading the repository to see what changed…</Loading> : null}
    {plan.error ? <ErrorNotice error={plan.error} title="The plan could not be made. Nothing was started." onRetry={() => plan.mutate(false)} /> : null}
    {value ? <>
      <p>{repositoryText(value)}</p>
      <DataTable caption={value.runs === 0 ? 'Nothing needs to run' : `${count(value.runs, 'stage')} will run, in this order`}
        rows={value.stages} rowKey={stage => stage.stage} empty="No stages." columns={[
          { id: 'stage', header: 'Stage', cell: stage => STAGES[stage.stage].label },
          { id: 'action', header: 'Action', cell: stage => <StatusWord tone={stage.action === 'blocked' ? 'fail' : 'none'}>{{ run: 'Run', skip: 'Keep', blocked: 'Cannot run' }[stage.action]}</StatusWord> },
          { id: 'reason', header: 'Why', cell: stage => stage.reasons.map(reasonText).join(', ') || (stage.action === 'skip' ? 'Up to date' : reasonText(stage.state)) },
        ]} />
      <label className="check"><input type="checkbox" checked={plan.variables ?? value.include_embeddings} disabled={plan.isPending || run.isPending}
        onChange={event => plan.mutate(event.target.checked)} /> Also prepare embeddings, for semantic search</label>
      <p className="row"><span className="muted">Plan</span> <Digest value={value.digest} label="plan digest" /></p>
    </> : null}
    {run.error ? <ErrorNotice error={run.error} title="The pipeline was not confirmed." /> : null}
    {value && !jobsEnabled ? <p className="muted">Background jobs are off on this server, so run the stages one at a time from the readiness list.</p> : null}
    <div className="dialog-actions">
      {value && jobsEnabled && value.runs > 0 ? <Button variant="primary" busy={run.isPending} disabled={!value.executable || plan.isPending} onClick={() => run.mutate(value)}>Run {count(value.runs, 'stage')}</Button> : null}
      {stale ? <Button onClick={() => { run.reset(); plan.mutate(value?.include_embeddings ?? false) }}>Make a new plan</Button> : null}
      <Button variant="quiet" onClick={onClose}>{value?.runs === 0 ? 'Close' : 'Cancel'}</Button>
    </div>
  </>
}
