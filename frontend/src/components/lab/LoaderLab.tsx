import { useMutation } from '@tanstack/react-query'
import { runLoaderDiff } from '../../api/lab'
import { Button, ErrorNotice, Panel } from '../../ui'
import { LoaderFindings } from './LoaderFindings'

const SEED = 12

export function LoaderLab() {
  const run = useMutation({ mutationFn: () => runLoaderDiff(SEED) })
  return <Panel title="What do file loaders let through?" className="lab-record-panel">
    <p>BuildLens makes a folder of test files: a link that leads outside, a fake secret, and files that are hidden, ignored, too large or not text. The loaders of LangChain and LlamaIndex read it, and BuildLens judges the same files. Your project is not read.</p>
    <div className="row"><Button variant="primary" busy={run.isPending} onClick={() => run.mutate()}>{run.data ? 'Run it again' : 'Make the folder and compare'}</Button>{run.isPending ? <span className="muted" role="status">Five loaders are reading the folder…</span> : null}</div>
    {run.error ? <ErrorNotice error={run.error} title="The comparison did not run." /> : null}
    {run.data ? <LoaderFindings report={run.data} /> : null}
  </Panel>
}
