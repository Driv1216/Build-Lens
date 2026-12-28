import type { ReactNode } from 'react'
import { pageHref, pageInfo, type PageId } from '../routes'
import { Page } from '../shell/Page'
import { Button, EmptyState, ErrorNotice, Loading } from '../ui'
import { Link } from 'react-router'
import { useProject } from './context'
import { useRunStage, useStageRuns } from './stages'

/** Waits for the snapshot, or offers to take the first one, before a page that reads it mounts. */
export function SnapshotRequired({ page, children }: { page: PageId; children: ReactNode }) {
  const { projectId, status, error, retry, adopt, snapshotId } = useProject()
  const run = useRunStage(projectId, adopt)
  const { running, failures } = useStageRuns(projectId, snapshotId)
  if (status === 'ready') return children
  const title = pageInfo(page).label
  if (status === 'loading') return <Page title={title}><Loading>Loading the snapshot…</Loading></Page>
  if (status === 'error') return <Page title={title}><ErrorNotice title="The snapshot could not be read." error={error} onRetry={retry} /></Page>
  const failed = failures.find(item => item.stage === 'snapshot')
  return <Page title={title}>
    <EmptyState title="This project has no snapshot yet." action={<div className="row">
      <Button variant="primary" busy={running.has('snapshot')} onClick={() => run.mutate({ stage: 'snapshot', snapshot: '' })}>Take a snapshot</Button>
      <Link to={pageHref(projectId, 'setup')}>See what comes next</Link></div>}>
      <p>This page describes one recorded state of the repository.</p>
    </EmptyState>
    {failed ? <ErrorNotice title="The snapshot was not taken." error={failed.error} /> : null}
  </Page>
}
