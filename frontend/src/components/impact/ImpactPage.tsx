import { useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router'
import { analyzeImpact, keepImpact, loadImpact, type ImpactInput, type ImpactReport, type ImpactSelection } from '../../api/impact'
import { ApiError, isAbort } from '../../api/http'
import { keys } from '../../api/keys'
import { pinned } from '../../api/query'
import { useProject } from '../../project/context'
import { Page } from '../../shell/Page'
import { Button, ErrorNotice, Loading, Tabs, TextField } from '../../ui'
import { Disclosure } from '../evidence/Codes'
import { ReadError, ReadView } from '../evidence/ReadView'
import { useAddress } from '../evidence/useExhibit'
import { useLink } from '../evidence/useLink'
import { visible } from '../evidence/visible'
import '../evidence/evidence.css'
import { CompareForm, EntityForm, OperationForm, PatchForm, SentenceForm, type CompareFields } from './ChangeForms'
import './impact.css'
import { EMPTY_OPERATION, type OperationFields } from './operations'
import { EvidenceTools, PrepareOffer } from './Prepare'
import { ReportView } from './ReportView'
import { savedReportsKey } from './savedKey'
import { SavedReports } from './SavedReports'

type Job = { input: ImpactInput; save: boolean }

/** What a change could affect. Fields live above the snapshot, so looking at another one keeps them. */
export function ImpactPage() {
  const { projectId, snapshotId } = useProject()
  const [params, change] = useAddress()
  const link = useLink()
  const client = useQueryClient()
  const entity = params.get('entity') ?? ''
  const reportId = params.get('report') ?? ''
  const flowRun = params.get('flow_run') ?? ''
  const entityTab = !params.get('from')
  const [operation, setOperation] = useState<OperationFields>(EMPTY_OPERATION)
  const [locator, setLocator] = useState('')
  const [compare, setCompare] = useState<CompareFields>({ other: '', files: '', rules: '' })
  const controller = useRef<AbortController | null>(null)
  const before: ImpactSelection = { snapshot_id: snapshotId, ...(flowRun ? { flow_run_id: flowRun } : {}) }

  const analysis = useMutation({
    mutationFn: ({ input, save }: Job) => {
      controller.current?.abort()
      controller.current = new AbortController()
      return analyzeImpact(projectId, input, save, controller.current.signal)
    },
    onSuccess: report => remember(report, false),
  })
  const keep = useMutation({
    mutationFn: async (input: ImpactInput) => {
      const { report, kept } = await keepImpact(projectId, input)
      if (!kept) throw new Error('The analysis used all its time, so there was none left to store it. Try again, or describe a smaller change.')
      return report
    },
    onSuccess: report => remember(report, true) })
  const saved = useQuery({ queryKey: ['project', projectId, 'impact-report', reportId], enabled: Boolean(reportId), ...pinned, queryFn: ({ signal }) => loadImpact(projectId, reportId, signal) })
  const entityInput: ImpactInput = { mode: 'entity', before, entity }
  const exposure = useQuery({
    queryKey: keys.analysis(projectId, snapshotId, 'impact', entity, flowRun), enabled: Boolean(entity && entityTab && !reportId && snapshotId), ...pinned,
    queryFn: ({ signal }) => analyzeImpact(projectId, entityInput, false, signal),
  })

  function remember(report: ImpactReport, kept: boolean) {
    if (kept) {
      client.setQueryData(['project', projectId, 'impact-report', report.result_digest], report)
      void client.invalidateQueries({ queryKey: savedReportsKey(projectId) })
    }
    change({ report: kept ? report.result_digest : null, evidence: null }, { replace: !kept })
  }
  function run(input: ImpactInput) { keep.reset(); change({ report: null, evidence: null }, { replace: true }); analysis.mutate({ input, save: false }) }
  function cancel() { controller.current?.abort(); analysis.reset() }
  const runner = { busy: analysis.isPending, onRun: run, onCancel: cancel }
  const input = analysis.variables?.input

  return <Page className="case" title="Check impact" description="What a change could affect. Every result holds only for the change you describe."
    actions={<Link to={link('claims')}>Check a claim</Link>}>
    <h2 className="visually-hidden">Describe the change</h2>
    <Tabs label="Start from" param="from" tabs={[
      { id: 'entity', label: 'Part of the code', content: () => <EntityForm entity={entity} onChoose={key => change({ entity: key, report: null, evidence: null })} /> },
      { id: 'change', label: 'One change', content: () => <OperationForm {...runner} before={before} fields={operation} onFields={setOperation} locator={locator} onLocator={setLocator} /> },
      { id: 'sentence', label: 'A sentence', content: () => <SentenceForm key={snapshotId} {...runner} before={before} /> },
      { id: 'patch', label: 'A patch', content: () => <PatchForm {...runner} before={before} /> },
      { id: 'snapshots', label: 'Two snapshots', content: () => <CompareForm {...runner} fields={compare} onFields={setCompare} flowRun={flowRun} /> },
    ]} />
    {reportId ? <ReadView query={saved} loading="Opening the report…" errorTitle="The report could not be opened.">{report => <>
      <div className="row"><strong>Kept report</strong><Button variant="quiet" onClick={() => change({ report: null, evidence: null })}>Close it</Button></div>
      <ReportView key={report.result_digest} report={report} saved /></>}</ReadView>
      : entityTab ? entity ? <section className="stack" aria-label="Affected code">
        <p>What depends on <code>{visible(entity)}</code></p>
        <ReadView query={exposure} loading="Following what depends on it…" errorTitle="The analysis could not run.">{report =>
          <ReportView key={report.result_digest} report={report} saved={false} onKeep={() => keep.mutate(entityInput)} keeping={keep.isPending} keepError={keep.error} />}</ReadView>
      </section> : null
        : <Result pending={analysis.isPending} error={analysis.error} input={input} report={analysis.data}
          onAgain={() => { if (input) run(input) }} onKeep={() => { if (input) keep.mutate(input) }} keeping={keep.isPending} keepError={keep.error} />}
    <section className="stack" aria-label="More">
      <Disclosure label="Kept reports" open={Boolean(reportId)}><SavedReports selected={reportId} onOpen={digest => change({ report: digest, evidence: null })} /></Disclosure>
      <EvidenceTools before={before} />
      <OlderFlowRun key={flowRun} value={flowRun} onUse={value => change({ flow_run: value || null }, { replace: true })} />
    </section>
  </Page>
}

function Result({ pending, error, input, report, onAgain, ...rest }: {
  pending: boolean; error: unknown; input?: ImpactInput; report?: ImpactReport
  onAgain: () => void; onKeep: () => void; keeping: boolean; keepError: unknown
}) {
  if (pending) return <Loading>Following the change…</Loading>
  if (error && !isAbort(error)) {
    if (input?.mode === 'hypothesis' && error instanceof ApiError && error.code === 'IMPACT_PREPARATION_REQUIRED') return <PrepareOffer sides={[input.before]} locators={input.locators} onReady={onAgain} />
    if (error instanceof ApiError && error.code === 'IMPACT_HYPOTHESIS_UNSUPPORTED') return <ErrorNotice error={error} title="This change does not fit the file."
      action={<span className="muted">Check the file, the function name and the field. They must be declared there, in a form that is supported.</span>} />
    return <ReadError error={error} title="The analysis could not run." onRetry={onAgain} />
  }
  if (!report || !input) return null
  const unread = report.gaps.includes('SUPPLEMENTAL_SYNTAX_UNAVAILABLE') && (input.mode === 'snapshots' || input.mode === 'patch')
    ? [...new Set(report.changes.filter(item => item.property === 'artifact_bytes' && item.comparison === 'modified').map(item => item.locator))] : []
  return <ReportView key={report.result_digest} report={report} saved={false} {...rest}>
    {unread.length ? <PrepareOffer sides={input.mode === 'snapshots' ? [input.before, input.after] : [input.before]} locators={unread} onReady={onAgain} /> : null}
  </ReportView>
}

function OlderFlowRun({ value, onUse }: { value: string; onUse: (value: string) => void }) {
  const [text, setText] = useState(value)
  return <Disclosure label={value ? 'Using an older flow model' : 'Use an older flow model'} open={Boolean(value)}>
    <form className="search-line impact-find" onSubmit={event => { event.preventDefault(); onUse(text.trim()) }}>
      <TextField label="Flow run ID" evidence value={text} hint="Leave it empty for the current run." onChange={event => setText(event.target.value)} /><Button type="submit">Use it</Button></form></Disclosure>
}
