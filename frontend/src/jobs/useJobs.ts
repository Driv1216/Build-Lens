import { useEffect, useRef } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { cancelJob, listJobs, retryJob, unfinished, type Job } from '../api/jobs'
import { keys } from '../api/keys'
import { pollInterval } from '../api/query'
import { announce } from '../ui'
import { jobName, jobStatus } from './words'

/** Recent jobs, newest first. Polls only while one is unfinished, slower as time passes. */
export function useJobs(project: string, enabled: boolean) {
  return useQuery({
    queryKey: keys.jobs(project), enabled, refetchOnWindowFocus: true,
    queryFn: ({ signal }) => listJobs(project, signal),
    refetchInterval: query => {
      const active = query.state.data?.items.filter(unfinished) ?? []
      if (!active.length) return false
      const newest = Math.max(...active.map(job => Date.parse(job.started_at ?? job.created_at)))
      return pollInterval(Date.now() - newest)
    },
  })
}

/** Announces finished jobs and refreshes what they changed. Mount once per project. */
export function useJobResults(project: string, jobs: Job[] | undefined) {
  const client = useQueryClient()
  const known = useRef<Map<string, Job['state']> | null>(null)
  useEffect(() => {
    if (!jobs) return
    const before = known.current
    known.current = new Map(jobs.map(job => [job.id, job.state]))
    if (!before) return
    const moved = jobs.filter(job => before.get(job.id) !== job.state)
    const finished = moved.filter(job => !unfinished(job))
    if (moved.length) void client.invalidateQueries({ queryKey: ['project', project, 'readiness'] })
    if (!finished.length) return
    void client.invalidateQueries({ queryKey: ['project', project, 'entities'] })
    if (finished.some(job => job.kind === 'snapshot.create')) void client.invalidateQueries({ queryKey: ['project', project, 'snapshots'] })
    announce(finished.map(job => `${jobName(job)}: ${jobStatus(job).word}.`).join(' '))
  }, [jobs, client, project])
}

export function useJobActions(project: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ action, job }: { action: 'cancel' | 'retry'; job: Job }) =>
      action === 'cancel' ? cancelJob(project, job) : retryJob(project, job),
    onSettled: () => client.invalidateQueries({ queryKey: keys.jobs(project) }),
  })
}
