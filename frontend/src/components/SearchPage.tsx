import { useProject } from '../project/context'
import { Page } from '../shell/Page'
import { SemanticSearchPanel } from './SemanticSearchPanel'
import '../legacy/ask.css'

export default function SearchPage() {
  const { projectId, snapshotId } = useProject()
  return <Page title="Search" description="Find exact source evidence in this snapshot.">
    <SemanticSearchPanel projectId={projectId} snapshotId={snapshotId} />
  </Page>
}
