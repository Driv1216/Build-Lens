import { useQuery } from '@tanstack/react-query'
import { getWorkers, unfinished, type Job } from '../api/jobs'
import { keys } from '../api/keys'
import { Button, ErrorNotice, Popover, StatusWord } from '../ui'
import { jobName, jobStatus } from './words'
import { useJobActions, useJobResults, useJobs } from './useJobs'

/** The shell mounts this only when the server reports that background jobs are enabled. */
export function JobsTray({ project }: { project: string }) {
  const jobs = useJobs(project, true)
  useJobResults(project, jobs.data?.items)
  const active = jobs.data?.items.filter(unfinished).length ?? 0
  const label = active ? `Jobs ${active}` : 'Jobs'
  return <Popover align="end" label={label} name={active ? `Jobs ${active} unfinished` : undefined}>
    {() => <JobList project={project} jobs={jobs.data?.items ?? []} loaded={jobs.data !== undefined} error={jobs.error} retry={() => void jobs.refetch()} />}
  </Popover>
}

function JobList({ project, jobs, loaded, error, retry }: { project: string; jobs: Job[]; loaded: boolean; error: unknown; retry: () => void }) {
  const actions = useJobActions(project)
  const stuck = jobs.some(job => job.waiting_reason === 'no_worker')
  const workers = useQuery({ queryKey: keys.workers, queryFn: ({ signal }) => getWorkers(signal) })
  const live = workers.data?.workers.filter(worker => worker.live).length
  return <div className="stack">
    <div className="row"><h2>Background jobs</h2>{live ? <span className="muted">{live} worker{live === 1 ? '' : 's'} running</span> : null}</div>
    {error ? <ErrorNotice error={error} onRetry={retry} /> : null}
    {actions.error ? <ErrorNotice error={actions.error} /> : null}
    {stuck || live === 0 ? <div className="notice notice-warn"><p>Queued jobs start when a worker runs. In a terminal: <code>buildlens worker</code></p></div> : null}
    {loaded && !jobs.length ? <p className="muted">No jobs yet for this project.</p> : null}
    <ul className="choice-list">{jobs.slice(0, 20).map(job => {
      const status = jobStatus(job)
      return <li key={job.id} className="job">
        <span><strong>{jobName(job)}</strong> <StatusWord tone={status.tone}>{status.word}</StatusWord>
          {job.error_code ? <> <code>{job.error_code}</code></> : null}
          {job.attempt > 1 ? <span className="muted"> · attempt {job.attempt} of {job.max_attempts}</span> : null}</span>
        {unfinished(job) && !job.cancel_requested ? <Button variant="quiet" onClick={() => actions.mutate({ action: 'cancel', job })} aria-label={`Cancel ${jobName(job)}`}>Cancel</Button> : null}
        {job.state === 'dead' ? <Button variant="quiet" onClick={() => actions.mutate({ action: 'retry', job })} aria-label={`Try ${jobName(job)} again`}>Try again</Button> : null}
      </li>
    })}</ul>
  </div>
}
