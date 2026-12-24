import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router'
import { getRunFile, listRuns, type LoaderReport, type RunListing, type Scores } from '../../api/lab'
import { AsyncView, DataTable, Panel, SelectField } from '../../ui'
import { useAddress } from '../evidence/useExhibit'
import { visible } from '../evidence/visible'
import { labKey } from './labKeys'
import { LoaderFindings } from './LoaderFindings'
import { ScoresView } from './ScoresView'
import { useLabLink } from './useLabLink'

const SHOWN = 20_000
const FILES: Record<string, string> = {
  'scores.json': 'Scores', 'summary.md': 'Written summary', 'manifest.json': 'Settings of the run', 'parity.json': 'Comparison with earlier results',
  'loader-diff.json': 'Loader safety', 'engineering.json': 'Packages and start-up time', 'ld2.json': 'Loader comparison', 'stores.json': 'Vector store comparison',
}
const PREFERRED = ['scores.json', 'loader-diff.json']

export function RunsBrowser() {
  const [params] = useAddress()
  const link = useLabLink()
  const id = params.get('run') ?? ''
  const list = useQuery({ queryKey: labKey('runs'), queryFn: ({ signal }) => listRuns(signal) })
  const run = list.data?.runs.find(item => item.run_id === id)
  return <>
    {id && list.data ? <Panel title={id} className="lab-record-panel" actions={<Link to={link('runs')}>All runs</Link>}>{run ? <Run key={id} run={run} /> : <p>This run is not stored on this machine.</p>}</Panel> : null}
    <Panel title="Stored runs"><p className="muted">Benchmarks are run from a terminal. This page only reads what they stored.</p>
      <AsyncView query={list} loading="Loading the runs…" errorTitle="The runs could not be read.">{({ runs }) => <DataTable caption="Stored benchmark runs" empty="No benchmark has been run on this machine." rows={runs} rowKey={item => item.run_id} selectedKey={id || undefined} columns={[
        { id: 'run', header: 'Run', cell: item => <Link to={link('runs', { run: item.run_id })}>{item.run_id}</Link>, sortValue: item => item.run_id },
        { id: 'files', header: 'What it stored', cell: item => item.files.map(name => FILES[name] ?? name).join(', ') || 'Nothing that can be shown' },
      ]} />}</AsyncView></Panel>
  </>
}

function Run({ run }: { run: RunListing }) {
  const [params, change] = useAddress()
  const wanted = params.get('file')
  const file = wanted && run.files.includes(wanted) ? wanted : PREFERRED.find(name => run.files.includes(name)) ?? run.files[0]
  const content = useQuery({ queryKey: labKey('runs', run.run_id, file ?? ''), queryFn: ({ signal }) => getRunFile(run.run_id, file!, signal), enabled: Boolean(file) })
  if (!file) return <p>The run stored nothing that can be shown here.</p>
  return <>
    {run.files.length > 1 ? <SelectField label="Show" className="lab-picker" value={file} onChange={event => change({ file: event.target.value })}>{run.files.map(name => <option key={name} value={name}>{FILES[name] ?? name}</option>)}</SelectField> : null}
    <AsyncView query={content} loading="Loading the record…" errorTitle="The record could not be read.">{value => file === 'scores.json' ? <ScoresView run={run.run_id} scores={value as Scores} />
      : file === 'loader-diff.json' ? <LoaderFindings report={value as LoaderReport} /> : <Record name={file} value={value} />}</AsyncView>
  </>
}

function Record({ name, value }: { name: string; value: unknown }) {
  const text = typeof value === 'object' && value !== null && 'markdown' in value ? String(value.markdown) : JSON.stringify(value, null, 2)
  return <><p className="muted">Shown as it was stored{text.length > SHOWN ? `. These are the first ${SHOWN.toLocaleString()} of ${text.length.toLocaleString()} characters` : ''}.</p>
    <pre className="lab-record lab-tall" tabIndex={0} role="region" aria-label={FILES[name] ?? name}>{visible(text.slice(0, SHOWN))}</pre></>
}
