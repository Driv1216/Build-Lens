import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { keys } from '../api/keys'
import { useDraft } from '../session/context'
import { ApprovalSheet, Button, ErrorNotice, Loading } from '../ui'
import { WriteError } from './operator/parts'
import { useState } from 'react'
import { operatorRequest } from '../api/operator'
import type { OperatorSession } from '../api/build'
import { phrase } from './operator/paired'
import { SessionGate } from '../session/SessionGate'
import { Page } from '../shell/Page'
import { Comparison, Registration, RevisionForm } from './EvaluationForms'
import './operator/observatory.css'

type Span = {id: string; parent: string | null; operation: string; offset_ns: number; duration_ns: number | null; exclusive_ns: number | null; status: string; error?: string}
type Observation = {kind: string; span: string | null; attributes: Record<string, unknown>}
type Row = {name?: string; split?: string; verdict?: string; id: string; fingerprint: string; created_at: string; state?: string; operation?: string; family?: string; purpose?: string; source?: string; slot?: string}
type Detail = Row & {trace?: string; experiment?: string; dataset?: string; resolution?: {clusters: number; single_trial: number | null; repeated_trials: number | null}; summary?: unknown; checks?: {findings: {code:string; classification:string; span:string}[]}; payload: {cases?:{traces:Record<string,string>}[]; split?:string; spans?: Span[]; events?: Observation[]; gaps?: string[]; cursor?: number; digest?: string; contract?: {expected: number}; proposal?: {calls: unknown[]}}; related?: {trace: string; kind: string}[]}
type RecordPage = {rows: Row[]; more: boolean}
type Form = Record<string, unknown>
const kinds = ['traces', 'datasets', 'experiments', 'trials', 'reviews', 'failures', 'findings', 'regressions', 'exports', 'attempts', 'feedback', 'archives']
const pretty = (value: unknown) => JSON.stringify(value, null, 2)
const duration = (ns: number | null) => ns === null ? 'unknown' : (ns / 1e6).toFixed(2) + ' ms'
const title = (row: Row) => row.name || row.operation || row.family || row.purpose || (row.slot !== undefined ? 'Trial ' + row.slot : row.id.slice(0, 12))

export function Timeline({ record, select }: {record: Detail; select: (s: Span) => void}) {
  const spans = record.payload.spans ?? []
  const events = record.payload.events ?? []
  const total = Math.max(1, ...spans.map(s => s.offset_ns + (s.duration_ns ?? 0)))
  const [focus, setFocus] = useState<string>()
  const usage = events.filter(e => e.kind === 'usage')
  return <section>
    <h2>Execution timeline</h2>
    <p className="note">A returned operation can still produce an incorrect result. Overlapping intervals share wall time.</p>
    {record.payload.gaps?.map(g => <span className="obs-gap" key={g}>{g.replaceAll('_', ' ')}</span>)}
    {!spans.length && <p>Native record order only. No measured spans.</p>}
    {spans.map(s => <div className="obs-span" key={s.id}>
      <button aria-pressed={focus === s.id} onClick={() => setFocus(focus === s.id ? undefined : s.id)}>
        {s.parent && '↳ '}{s.operation}<small>{s.error || s.status}, {duration(s.duration_ns)}</small>
      </button>
      {s.duration_ns != null && <div className="obs-track"><i style={{left: (100*s.offset_ns/total)+'%', width: (100*(s.duration_ns ?? 0)/total)+'%'}} /></div>}
      {focus === s.id && <div className="obs-detail">
        <p>Exclusive time {duration(s.exclusive_ns)}, Parent {s.parent ?? 'root'}</p>
        <button onClick={() => select(s)}>Investigate this span</button>
      </div>}
    </div>)}
    {usage.map((e,i) => <p key={i}>Generation {i+1}, {String(e.attributes.input ?? 'unknown')} input tokens, {String(e.attributes.output ?? 'unknown')} output tokens, {e.attributes.estimated_usd != null ? '$'+String(e.attributes.estimated_usd)+' estimated' : 'Cost unknown'}</p>)}
    {record.checks?.findings.map((f,i) => <div key={i} className="obs-line">
      <span>{f.classification}, {f.code.replaceAll('_',' ')}</span>
      <button onClick={() => setFocus(f.span)}>Locate span</button>
    </div>)}
    {record.summary !== undefined && <details><summary>Timing and cost coverage</summary><pre>{pretty(record.summary)}</pre></details>}
    <h3>Evidence</h3>
    {events.map((e,i) => (!focus || e.span === focus) && <details key={i}><summary>#{i}, {e.kind}</summary><pre>{pretty(e.attributes)}</pre></details>)}
  </section>
}

const PAGES: Record<string, { title: string; kind: string; description: string }> = {
  runs: { title: 'Activity', kind: 'traces', description: 'What BuildLens itself did: timing, model use and recorded gaps for each run.' },
  evaluations: { title: 'Evaluations', kind: 'experiments', description: 'Datasets, experiments and their reviewed results.' },
  failures: { title: 'Debug', kind: 'failures', description: 'Failures captured from traces, with their diagnosis and regression cases.' },
}

export default function Observatory({page}: {page: string}) {
  const { title, kind, description } = PAGES[page]
  return <Page title={title} description={description} className="obs">
    <SessionGate>{session => <Workbench key={kind} session={session} initial={kind} />}</SessionGate>
  </Page>
}

function Workbench({session, initial}: {session: OperatorSession; initial: string}) {
  const [kind, setKind] = useState(initial)
  const client = useQueryClient()
  const [offset, setOffset] = useState(0)
  const [owner, setOwner] = useState('')
  const [id, setId] = useState('')
  const [approving, setApproving] = useState(false)
  const [error, setError] = useState('')
  const [response, setResponse] = useState<unknown>()
  const [action, setAction] = useState('')
  const [body, setBody] = useState('')
  const [judge, setJudge] = useDraft('trace-judge')
  const [reviewed, setReviewed] = useState(false)
  const prefix = keys.paired(session.project, 'observability')
  const api = <T,>(path: string, body?: object, signal?: AbortSignal) => operatorRequest<T>(session, 'observability/' + path, { body, signal })
  const list = useQuery({
    queryKey: [...prefix, kind, 'list', offset, owner],
    queryFn: ({ signal }) => operatorRequest<RecordPage>(session, 'observability/records/' + kind, { signal, query: { offset, owner: owner || undefined } }),
  })
  const page = list.data
  const detail = useQuery({
    queryKey: [...prefix, kind, 'record', id], enabled: Boolean(id),
    queryFn: ({ signal }) => api<Detail>('records/' + kind + '/' + encodeURIComponent(id), undefined, signal),
  })
  const record = detail.data
  const operation = useMutation({ mutationFn: (work: () => Promise<void>) => work() })
  const busy = operation.isPending
  const perform = operation.mutate
  function browse(next: string, filter = '') {
    setKind(next); setOffset(0); setOwner(filter); open('')
  }
  function openRelated(collection: string, id: string) {
    browse(collection)
    open(id)
  }
  function open(id: string) {
    setId(id); setResponse(undefined); setAction(''); setReviewed(false); setApproving(false); setError(''); operation.reset()
  }
  function edit(name: string, template: Form) {
    setAction(name); setBody(pretty(template)); setResponse(undefined)
  }
  function send(name: string, data: object) {
    void perform(async () => {
      setError('')
      try {
        const result = await api<Form>(name, data)
        setResponse(result); setAction(''); setReviewed(false)
      } finally { await client.invalidateQueries({ queryKey: prefix }) }
    })
  }
  function incident(span?: string) {
    const operation = record?.payload.spans?.find(s => s.id === span)?.operation.split('.')[0] ?? ''
    const families: Record<string,string> = {ask:'rag',tools:'tool',semantic_catalog:'semantic',semantic_generation:'semantic',flow_trace_service:'flow',investigations:'investigation',builds:'build',build_agent:'build',build_verification:'verification',agent_runtime:'runtime',runtime_journal:'runtime',runtime_native:'runtime',project_memory:'memory',learning:'explain',evidence:'claims',runtime_localization:'diagnosis',runtime_variants:'diagnosis'}
    const family = families[operation] ?? (operation || 'retrieval')
    edit('failures', {trace:record?.id,...(span ? {span}:{event:0}),family,symptom:'',expected:{required:[],forbidden:[]}})
  }
  const exportAction = (name: string, limit = 1) => send('dispatch', {limit, export: record?.id, action: name, digest: record?.payload.digest, cursor: record?.payload.cursor})
  return <>
    <div className="tablist" role="group" aria-label="Kinds of record">
      {kinds.map(k => <button key={k} disabled={busy} aria-pressed={k === kind} onClick={() => browse(k)}>{phrase(k)}</button>)}
    </div>
    {error && <p role="alert" className="error">{error}</p>}
    <WriteError error={operation.error} />
    <div className="obs-grid">
      <aside className="card">
        <div className="obs-line"><h2>{phrase(kind)}</h2><Button variant="quiet" disabled={busy} busy={list.isFetching} onClick={() => void client.invalidateQueries({ queryKey: prefix })}>Refresh</Button></div>
        {owner && <button onClick={() => browse(kind)}>Clear filter</button>}
        {list.error ? <ErrorNotice error={list.error} onRetry={() => void list.refetch()} /> : !page
          ? <Loading>Loading records…</Loading> : !page.rows.length ? <p className="muted">No records on this page.</p> : null}
        {page?.rows.map(r => <button key={r.id} disabled={busy} aria-pressed={record?.id === r.id} onClick={() => open(r.id)}>
          {title(r)}<small>{r.verdict || r.state || r.source || r.split}, {new Date(r.created_at).toLocaleString()}</small>
        </button>)}
        <div className="obs-line"><button disabled={!offset || busy} onClick={() => setOffset(offset-50)}>Previous</button><button disabled={!page?.more || busy} onClick={() => setOffset(offset+50)}>Next</button></div>
      </aside>
      <article className="card">
        <fieldset disabled={busy}>
          <div className="obs-line">
            {kind === 'traces' && <>
              <button onClick={() => perform(async () => setResponse(await api('analytics')))}>Recent latency and cost</button>
              <button onClick={() => edit('retention',{days:30})}>Preview retention</button>
              <button onClick={() => edit('history', {kind: 'workflow', id: ''})}>Reconstruct history</button>
              <button onClick={() => perform(async () => setResponse(await api('health')))}>Capture health</button>
            </>}
            {kind === 'datasets' && <button onClick={() => edit('datasets', {name: '', family: 'retrieval', split: 'development', rubric: '', cases: [{name: '', cluster: '', stratum: '', snapshot: '', query: '', provenance: '', oracle: {required: []}}]})}>Advanced revision JSON</button>}
            {kind === 'archives' && <button onClick={() => edit('archives', {name: ''})}>Import historical run</button>}
          </div>
          {kind === 'datasets' && <RevisionForm send={send} />}
          {kind === 'archives' && <button onClick={() => edit('bundles', {family:'flow', fingerprint:''})}>Score retained bundle</button>}
          {id && detail.error ? <ErrorNotice error={detail.error} onRetry={() => void detail.refetch()} /> : id && !record ? <Loading>Loading the record…</Loading> : null}
          {!id && !action && <p>Select a record to inspect its evidence and available actions.</p>}
          {record && <>
            <h2>{title(record)}, {record.state || record.source}</h2><code>{record.id}</code>
            <div className="obs-line">
              {record.trace && <button onClick={() => openRelated('traces',record.trace!)}>Source trace</button>}
              {record.experiment && <button onClick={() => openRelated('experiments',record.experiment!)}>Parent experiment</button>}
              {record.dataset && <button onClick={() => openRelated('datasets',record.dataset!)}>Dataset revision</button>}
            </div>
            {kind === 'traces' && <>
              <Timeline key={record.id} record={record} select={s => incident(s.id)} />
              <button onClick={() => incident()}>Investigate an event</button>
              {record.related?.map((r,i) => <button key={i} onClick={() => open(r.trace)}>Shared {r.kind}, {r.trace.slice(0,8)}</button>)}
            </>}
            {kind === 'datasets' && <Registration key={record.id} id={record.id} family={record.family} send={send}
              replay={Object.keys(record.payload.cases?.[0]?.traces ?? {})} regression={record.payload.split === 'regression'} resolution={record.resolution} />}
            {kind === 'experiments' && <>
              <p>{record.payload.cursor} of {record.payload.contract?.expected} trial slots settled</p>
              <progress value={record.payload.cursor} max={record.payload.contract?.expected} />
              <div className="obs-line">
                {(record.state === 'ready' ? ['advance','pause','cancel'] : record.state === 'paused' ? ['resume','cancel'] : record.state === 'running' ? ['recover'] : []).map(a => <button key={a} onClick={() => send('control', {experiment: record.id, fingerprint: record.fingerprint, action:a})}>{a}</button>)}
                <button onClick={() => browse('trials',record.id)}>Inspect trials</button>
              </div>
              <label>Judge fingerprint for calibration (optional)<input value={judge} onChange={e => setJudge(e.target.value)} /></label>
              <button onClick={() => perform(async () => setResponse(await api('reports/'+record.id+(judge ? '?judge='+encodeURIComponent(judge) : ''))))}>Compare arms</button>
            </>}
            {kind === 'trials' && <button onClick={() => browse('reviews',record.id)}>Review history</button>}
            {kind === 'trials' && <button onClick={() => perform(async () => {
              const packet = await api<{packet:string}>('packets/'+record.id)
              edit('reviews', {trial:record.id,packet:packet.packet,reviewer:'',source:'human',decision:'abstain',evidence:[packet.packet],rationale:''})
              setResponse(packet)
            })}>Open review packet</button>}
            {kind === 'failures' && <div className="obs-line">
              <button onClick={() => edit('findings',{incident:record.id,hypothesis:'',prediction:'',refuter:'',evidence:[record.trace]})}>Record hypothesis</button>
              <button onClick={() => browse('findings',record.id)}>Findings</button>
              <button onClick={() => browse('regressions',record.id)}>Regression cases</button>
              <button onClick={() => edit('promote',{incident:record.id,good:'',name:'',cluster:'',rubric:''})}>Create regression</button>
            </div>}
            {((kind === 'traces' && record.source === 'observed') || (kind === 'experiments' && record.state === 'complete')) && <details>
              <summary>LangSmith disclosure</summary>
              <label><input type="checkbox" checked={reviewed} onChange={e => setReviewed(e.target.checked)} /> I reviewed workspace access, automations, retention and cost.</label>
              <button disabled={!reviewed} onClick={() => send('preview',{source:record.id,purpose:kind === 'traces' ? 'trace':'experiment',workspace_reviewed:true, automations_reviewed:true, retention_and_cost_reviewed:true})}>Prepare local preview</button>
            </details>}
            {kind === 'exports' && <>
              <p>{record.payload.cursor} of {record.payload.proposal?.calls.length} requests acknowledged</p>
              {record.state === 'unknown' && <p className="obs-gap">The remote service may already have accepted this request. Sending is paused.</p>}
              {record.state === 'partial' && <p className="obs-gap">The receiver reported partial ingestion. A retry could duplicate spans.</p>}
              <pre>{pretty(record.payload.proposal)}</pre>
              <details><summary>Feedback coverage and disagreements</summary><pre>{pretty(record.summary)}</pre></details>
              <ApprovalSheet request={approving && record.payload.digest ? {
                title: 'Approve this disclosure', digest: record.payload.digest,
                effect: <p>Authorize the recorded export. Each send is a separate step.</p>,
                scope: [{ label: 'Exact proposal', value: <pre>{pretty(record.payload.proposal)}</pre> }],
                notProven: ['That the receiver will accept the export or keep it private.'],
              } : null} busy={busy} onClose={() => setApproving(false)} onApprove={() => { setApproving(false); exportAction('approve') }} />
              <button onClick={() => browse('attempts',record.id)}>Delivery history</button>
              <div className="obs-line">
                {record.state === 'preview' && <Button disabled={!record.payload.digest} onClick={() => setApproving(true)}>Review this disclosure</Button>}
                {record.state === 'approved' && <button onClick={() => exportAction('send')}>Send next request</button>}
                {record.state === 'approved' && <button onClick={() => exportAction('send',8)}>Send up to 8 requests</button>}
                {record.state === 'unknown' && <button onClick={() => exportAction('reconcile')}>Reconcile remote record</button>}
                {record.state === 'sending' && <button onClick={() => exportAction('recover')}>Recover expired attempt</button>}
                {record.state === 'delivered' && <button onClick={() => exportAction('feedback')}>Fetch next run’s feedback</button>}
                {record.state !== 'revoked' && record.state !== 'sending' && <button onClick={() => exportAction('revoke')}>Revoke future access</button>}
              </div>
            </>}
            {kind !== 'exports' && <details><summary>Retained record</summary><pre>{pretty(record.payload)}</pre></details>}
          </>}
          {kind === 'trials' && record && response !== null && typeof response === 'object' && 'packet' in response &&
            <button onClick={() => send('judge',{trial:record.id,packet:response.packet})}>Request registered local relevance assessment</button>}
          {response !== null && typeof response === 'object' && 'proposal' in response && 'id' in response &&
            <button onClick={() => openRelated('exports',String(response.id))}>Review export details</button>}
          <Comparison value={response} />
          {response !== undefined && <section aria-label="Result"><h3>Result</h3><pre>{pretty(response)}</pre></section>}
          {typeof response === 'object' && response && 'removed' in response && response.removed === false && 'digest' in response && 'days' in response &&
            <button onClick={() => edit('retention', {days:response.days,confirmation:response.digest})}>Review deletion of selected unpinned traces</button>}
          {action && <form onSubmit={e => {
            e.preventDefault()
            try { send(action, JSON.parse(body)) } catch { setError('Enter a valid JSON object.') }
          }}>
            <label>{action}, request JSON<textarea rows={14} spellCheck={false} value={body} onChange={e => setBody(e.target.value)} /></label>
            <div className="obs-line"><button>Submit {action}</button><button type="button" onClick={() => setAction('')}>Discard</button></div>
          </form>}
        </fieldset>
      </article>
    </div>
  </>
}
