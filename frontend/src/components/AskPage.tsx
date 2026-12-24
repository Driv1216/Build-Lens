import { useQuery } from '@tanstack/react-query'
import { getEmbeddings } from '../api/embeddings'
import { keys } from '../api/keys'
import { useProject } from '../project/context'
import { Page } from '../shell/Page'
import { AskPanel } from './AskPanel'
import '../legacy/ask.css'

export default function AskPage() {
  const { projectId, snapshotId } = useProject()
  const status = useQuery({ queryKey: keys.stage(projectId, snapshotId, 'embeddings'), queryFn: ({ signal }) => getEmbeddings(projectId, snapshotId, signal) })
  // A new content or embedding run makes the answer on screen describe older evidence.
  const authority = `${status.data?.active_processing_run_id ?? ''}/${status.data?.active_run?.run_id ?? ''}`
  return <Page title="Ask" description="Ask about this snapshot. Every statement cites the source it came from.">
    <AskPanel projectId={projectId} snapshotId={snapshotId} invalidation={status.data ? authority : ''} />
  </Page>
}
