import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiError } from '../api/http'
import { keys } from '../api/keys'
import type { ModelRoute } from '../api/build'
import { useProject } from '../project/context'
import { useDraft } from '../session/context'
import { ApprovalSheet, Button, Dialog, ErrorNotice, Loading, Panel, TextField } from '../ui'
import { Raw, WriteError } from './operator/parts'
import { routeScope } from './operator/route'
import { useState } from 'react'
import { operatorRequest } from '../api/operator'
import type { OperatorSession } from '../api/build'
import { SessionGate } from '../session/SessionGate'
import { Page } from '../shell/Page'
import './operator/observatory.css'
import './operator/media.css'

type Session = OperatorSession
type Row = { id: string; state: string; purpose: string; created: string; profile?: {width: number; height: number; state: string; policy: string}; scope?: {checkpoint: string} }
type Region = {page: number; order: number; text: string; kind: string; box: number[]; links: string[][]}
type Detail = { total: number; page: {width: number; height: number; ocr: string}; regions: Region[]; trace: {stage: string}[] }
type Measurement = {browser: Record<string, boolean | number | null>; coherent: boolean; pixel: {changed: number | null}; specification: {matched: boolean | null}; semantic: string}
type Ref = {id: string; revision: string; page: number; revoked: string | null}
const pretty = (data: unknown) => JSON.stringify(data, null, 2)
const failures: Record<string, string> = {
  MEDIA_PROVIDER_RATE_LIMITED: 'The provider rate limit was reached. Wait before preparing a new request.',
  MEDIA_PROVIDER_CONFIGURATION_INVALID: 'Check the configured vision provider before preparing another request.',
  MEDIA_PROVIDER_CONTEXT_REJECTED: 'The provider rejected the request size.',
  MEDIA_DELIVERY_UNKNOWN: 'Delivery is unknown. Check the retained request before sending anything else.',
  MEDIA_DISCLOSURE_DENIED: 'The request could not be authorized. Check the evidence, destination and disclosure restrictions.',
  MEDIA_SENSITIVE_CONTENT: 'The request was refused because it contained sensitive content.',
  MEDIA_UNAVAILABLE: 'Private media storage or processing is unavailable right now.',
  INVALID_MEDIA_EVIDENCE: 'The media evidence could not be validated.',
  MEDIA_LIMIT: 'The uploaded file exceeded the server size limit.',
  MEDIA_EVIDENCE_REQUIRED: 'Select matching evidence before continuing.',
  MEDIA_CLAIM_BINDING_REQUIRED: 'The referenced claim must include evidence from this artifact.',
}
const message = (e: unknown) => e instanceof ApiError ? (failures[e.code] ?? e.message) + ' (' + e.code + ')' : e instanceof Error ? e.message : 'Operation unavailable'
const api = <T,>(s: Session, path: string, body?: object, signal?: AbortSignal) => operatorRequest<T>(s, 'media' + path, { body, signal })
const base = (s: Session) => '/api/v1/projects/' + encodeURIComponent(s.project) + '/media'

export default function MediaWorkspace({visual}: {visual: boolean}) {
  return <Page title={visual ? 'Visual' : 'Artifacts'} className="obs media"
    description={visual ? 'Compare protected observations of the interface and inspect the source behind them.' : 'Private documents and images for this project: their structure, and the evidence found in them.'}>
    <SessionGate>{session => <Library session={session} visual={visual} key={String(visual)} />}</SessionGate>
  </Page>
}

function Library({session, visual}: {session: Session; visual: boolean}) {
  const client = useQueryClient()
  const [selected, select] = useState('')
  const [confirm, setConfirm] = useState<null | { kind: 'reconcile' } | { kind: 'revoke'; id: string }>(null)
  const prefix = keys.paired(session.project, 'media')
  const list = useQuery({ queryKey: [...prefix, visual ? 'observations' : 'artifacts'],
    queryFn: ({ signal }) => api<Row[]>(session, visual ? '/observations' : '', undefined, signal) })
  const references = useQuery({ queryKey: [...prefix, 'references'], queryFn: ({ signal }) => api<Ref[]>(session, '/references', undefined, signal) })
  const rows = list.data
  const refs = references.data ?? []
  const reload = () => client.invalidateQueries({ queryKey: prefix })
  const update = useMutation({ mutationFn: (path: string) => api(session, path, {}), onSuccess: () => setConfirm(null), onSettled: reload })
  const row = rows?.find(r => r.id === selected) ?? rows?.find(r => visual || r.state === 'available')
  return <>
    {visual ? <Planner session={session} /> : <Upload session={session} done={id => { select(id); reload() }} />}
    <WriteError error={update.error} title={update.error instanceof ApiError ? failures[update.error.code] : undefined} />
    {list.error && <ErrorNotice error={list.error} onRetry={() => void list.refetch()} />}
    {!visual && rows?.some(r=>r.state==='staged') && <details><summary>Incomplete imports</summary>
      {rows.filter(r=>r.state==='staged').map(r=><button key={r.id} disabled={update.isPending} onClick={()=>{
        update.mutate('/artifacts/' + r.id + '/process')
      }}>Retry processing · {r.id.slice(0,8)}</button>)}
      <button className="disclosure" disabled={update.isPending} onClick={() => setConfirm({ kind: 'reconcile' })}>Reconcile interrupted imports</button></details>}
    <div className="obs-grid"><aside className="card">
      <div className="section-heading"><h2>{visual ? 'Observations' : 'Revisions'}</h2><button className="disclosure" onClick={reload}>Refresh</button></div>
      {list.isPending && <p role="status">Loading…</p>}
      {rows?.length === 0 && <p className="note">{visual ? 'A completed protected capture will appear here.' : 'Admit an image or PDF to begin.'}</p>}
      {rows?.map(r => <button key={r.id} disabled={!visual && r.state !== 'available'} onClick={() => select(r.id)} aria-pressed={r.id === row?.id}>
        {r.profile ? r.profile.width + ' × ' + r.profile.height + ' · ' + r.profile.state : r.purpose + ' · ' + r.state}
        <small>{new Date(r.created).toLocaleString()} · {r.id.slice(0,8)}</small></button>)}
      <h3>Approved references</h3>
      {references.error ? <ErrorNotice error={references.error} onRetry={() => void references.refetch()} /> : references.isPending ? <Loading>Reading references…</Loading> : !refs.length ? <p>No references recorded.</p> : null}
      {refs.map(ref => <div className="media-ref" key={ref.id}><code>{ref.id}</code><small>Revision {ref.revision.slice(0,8)} · Page {ref.page}</small>
        {ref.revoked ? 'Revoked' : <button className="disclosure" disabled={update.isPending} onClick={() => setConfirm({ kind: 'revoke', id: ref.id })}>Revoke</button>}</div>)}
    </aside>
    {row && (visual ? <Observation key={row.id} session={session} row={row} rows={rows ?? []} /> :
      <Artifact key={row.id} session={session} row={row} reload={reload} />)}
    </div>
    <Dialog open={confirm !== null} title={confirm?.kind === 'reconcile' ? 'Reconcile interrupted imports?' : 'Revoke this reference?'} onClose={() => setConfirm(null)}>
      <p>{confirm?.kind === 'reconcile'
        ? 'Finish durable publications and discard incomplete staging older than one hour?'
        : 'This reference will no longer be approved for future operations.'}</p>
      <WriteError error={update.error} title={update.error instanceof ApiError ? failures[update.error.code] : undefined} />
      <div className="dialog-actions">
        <Button variant={confirm?.kind === 'revoke' ? 'danger' : 'primary'} busy={update.isPending} onClick={() => {
          if (!confirm) return
          update.mutate(confirm.kind === 'reconcile' ? '/reconcile' : '/references/' + confirm.id + '/revoke')
        }}>{confirm?.kind === 'reconcile' ? 'Reconcile imports' : 'Revoke reference'}</Button>
        <Button variant="quiet" onClick={() => setConfirm(null)}>Cancel</Button>
      </div>
    </Dialog>
  </>
}

function Upload({session, done}: {session:Session; done:(id:string)=>void}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  return <details><summary>Admit a file</summary><form className="card" onSubmit={async e => {
    e.preventDefault()
    const form = e.currentTarget
    const data = new FormData(form)
    const file = data.get('file') as File
    setError(''); setBusy(true)
    try {
      if (file.size > 8 * 1024 ** 2) throw Error('Files must be 8 MiB or smaller.')
      const bytes = new Uint8Array(await file.arrayBuffer())
      const sha = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)), b => b.toString(16).padStart(2,'0')).join('')
      let raw = ''
      for (let i=0;i<bytes.length;i+=16384) raw += String.fromCharCode(...bytes.subarray(i,i+16384))
      const result = await api<{revision:string}>(session, '/admit', {data:btoa(raw), sha, mime:file.type, purpose:data.get('purpose'), parent:data.get('parent') || null, classification:data.get('classification'), consent:true})
      form.reset(); done(result.revision)
    } catch (err) { setError(message(err)) } finally { setBusy(false) }
  }}>
    <label>PNG, JPEG or PDF · up to 8 MiB<input name="file" type="file" required accept="image/png,image/jpeg,application/pdf"/></label>
    <label>Purpose<select name="purpose">{['observation','specification','design','diagram'].map(t => <option key={t}>{t}</option>)}</select></label>
    <label>Parent revision for a derivative<input name="parent" /></label>
    <label>Disclosure<select name="classification"><option value="local_only">Local only</option><option value="approval_required">Require approval for each external request</option></select></label>
    <label><input required type="checkbox"/> Retain this file and its derived evidence in this project</label>
    <button disabled={busy}>{busy ? 'Processing…' : 'Admit and inspect'}</button>
    {error && <p role="alert">{error}</p>}
  </form></details>
}

function Artifact({session,row,reload}:{session:Session;row:Row;reload:()=>void}) {
  const [page, setPage] = useState(1)
  const [active, focus] = useState<Region>()
  const path = '/artifacts/' + row.id
  const query = useQuery({ queryKey: keys.paired(session.project, 'media', row.id, page),
    queryFn: ({ signal }) => api<Detail>(session, path + '?page=' + page, undefined, signal) })
  const detail = query.data
  const reference = useMutation({
    mutationFn: (confirmation?: string) => api<{ confirmation?: string; intent?: object }>(session, '/references', { revision: row.id, page, confirmation }),
    onSuccess: (_, confirmation) => { if (confirmation) reload() },
  })
  const preview = reference.data
  const reviewing = reference.isPending
  const turn = (n: number) => { focus(undefined); reference.reset(); setPage(n) }
  return <section className="card"><code>{row.id}</code>
    {query.error ? <ErrorNotice error={query.error} onRetry={() => void query.refetch()} /> : query.isPending ? <Loading>Reading the page…</Loading> : null}
    {detail && <>
      <div className="obs-line"><button disabled={reviewing||page===1} onClick={() => turn(page-1)}>Previous</button>
        <strong>Page {page} of {detail.total}</strong><button disabled={reviewing||page>=detail.total} onClick={() => turn(page+1)}>Next</button>
        <span>OCR {detail.page.ocr}</span></div>
      <div className="media-page"><img src={base(session)+path+'/pages/'+page} alt={'Canonical page '+page} />
        {active && <svg aria-hidden="true" viewBox={'0 0 '+detail.page.width+' '+detail.page.height}><rect x={active.box[0]} y={active.box[1]} width={active.box[2]-active.box[0]} height={active.box[3]-active.box[1]} /></svg>}</div>
      <p className="note">{detail.trace.map(e => e.stage).join(' → ')}</p>
      <h3>Reading order</h3><div className="media-regions">{detail.regions.map(r => <button key={r.order} aria-pressed={r===active} onClick={() => focus(r)}>
        {r.page}.{r.order} · {r.kind} {r.text}<small>{r.links.map(l => l.join(' → ')).join(' · ')}</small></button>)}</div>
      {['design','specification'].includes(row.purpose) && <div className="obs-line">
        <Button busy={reviewing} onClick={() => reference.mutate(undefined)}>Review as reference</Button>
        <ApprovalSheet request={preview?.confirmation ? {
          title: 'Approve this reference', digest: preview.confirmation,
          effect: <p>Allow this page to serve as a reference for future project comparisons.</p>,
          scope: [{ label: 'Revision', value: row.id }, { label: 'Page', value: page }, { label: 'Intent', value: <pre>{pretty(preview.intent)}</pre> }],
          notProven: ['That a future implementation will match this reference.'],
        } : null} busy={reviewing} error={reference.error} onApprove={digest => reference.mutate(digest)} onClose={() => reference.reset()} />
      </div>}
      <Connections key={page+'.'+active?.order} session={session} path={path} active={active}/>
      <Ask key={page} session={session} row={row} page={page}/>
    </>}
    <WriteError error={reference.error} />
  </section>
}

function Connections({session,path,active}:{session:Session;path:string;active?:Region}) {
  const { snapshotId } = useProject()
  const [result,show]=useState<unknown>()
  const [busy,wait]=useState(false)
  const [error,setError]=useState('')
  async function submit(action:string,body:object){
    wait(true);setError('');show(undefined)
    try{show(await api(session,path+action,body))}catch(e){setError(message(e))}finally{wait(false)}
  }
  return <details><summary>Local index and source associations</summary>
    <button disabled={busy} onClick={()=>submit('/index',{})}>Index next batch with available encoders</button>
    {!active?<p>Select a region to link it to source.</p>:<form onSubmit={e=>{
      e.preventDefault()
      const form=new FormData(e.currentTarget)
      void submit('/relationships',{snapshot:snapshotId,locator:form.get('locator'),
        region:active.page+'.'+active.order,observation:form.get('observation')||null,
        impact:form.get('impact')||null,contradiction:form.has('contradiction')})
    }}>
      {!snapshotId ? <p>Choose a snapshot to link source.</p> : null}
      <label>Source path<input name="locator" required/></label>
      <label>Impact report digest, if available<input name="impact"/></label>
      <label>Observation ID, if available<input name="observation"/></label>
      <label><input type="checkbox" name="contradiction"/> Mark as disputed</label>
      <button disabled={busy || !snapshotId}>Link region {active.page}.{active.order}</button>
    </form>}
    {result!==undefined&&<pre>{pretty(result)}</pre>}{error&&<p role="alert">{error}</p>}</details>
}

type Answer = {
  review: string; plan: { route?: ModelRoute; provider: string; model: string; request: string; local_upper_estimate: number }
  disclosure: { classification: string; dependencies: string[] }; evidence: { items: Region[]; missing: string[] }; interpretation?: string
}

function Ask({session, row, page}: {session: Session; row: Row; page: number}) {
  const [query, setQuery] = useDraft('artifact-question/' + row.id + '/' + page)
  const [reviewing, setReviewing] = useState(false)
  const request = useMutation({
    mutationFn: ({ generate, reviewed }: { generate: boolean; reviewed?: Answer }) => api<Answer>(session, '/ask', { ask: {
      request: reviewed?.plan.request ?? crypto.randomUUID(), operation: generate ? 'generate' : 'search',
      search: { query, revisions: [row.id], image: generate ? row.id : null, page }, approval: reviewed?.review ?? null,
    } }),
  })
  const result = request.data
  const preview = request.variables?.generate && !request.variables.reviewed ? result : undefined
  const allowed = preview && preview.evidence.items.length > 0 && preview.disclosure.dependencies?.length && preview.plan.model &&
    preview.plan.local_upper_estimate <= 512000 && (preview.disclosure.classification === 'approval_required' ||
      (preview.disclosure.classification === 'local_only' && preview.plan.route?.locality === 'loopback_attested'))
  return <Panel title="Ask about this artifact" level={3}>
    <TextField label="Engineering question" disabled={request.isPending} value={query} onChange={event => { setQuery(event.target.value); request.reset() }} />
    <div className="row">
      <Button disabled={!query.trim() || request.isPending} onClick={() => request.mutate({ generate: false })}>Search locally</Button>
      <Button disabled={!query.trim() || request.isPending} onClick={() => request.mutate({ generate: true })}>Preview vision request</Button>
    </div>
    {request.isPending && <Loading>Reading evidence…</Loading>}
    {request.error && <WriteError error={request.error} title={request.error instanceof ApiError ? failures[request.error.code] : undefined} />}
    {result && <>
      <p>Missing evidence roles · {result.evidence.missing.join(', ') || 'None'}</p>
      {result.evidence.items.map((item, i) => <p key={i}>Page {item.page} · {item.text}</p>)}
      {result.interpretation && <p className="interpretation">Model interpretation · {result.interpretation}</p>}
    </>}
    {preview && <>
      <Raw label="Exact request" value={preview.plan} />
      <p>Disclosure · {preview.disclosure.classification.replaceAll('_', ' ')}</p>
      {allowed ? <Button onClick={() => setReviewing(true)}>Review request</Button> : <p>This preview lacks eligible evidence or a permitted destination, or exceeds the size limit.</p>}
      <ApprovalSheet request={reviewing ? {
        title: 'Send this vision request', digest: preview.review,
        effect: <p>Send this page and prompt once to {preview.plan.provider}, using {preview.plan.model}.</p>,
        scope: [{ label: 'Revision', value: row.id }, { label: 'Page', value: page }, ...routeScope(preview.plan.route),
          { label: 'Request', value: <pre>{pretty(preview.plan)}</pre> }],
        notProven: ['That the interpretation is accurate.', 'How the provider retains the image or its contents.'],
      } : null} busy={request.isPending} error={request.error} onClose={() => setReviewing(false)} onApprove={digest => {
        if (digest !== preview.review) return
        setReviewing(false)
        request.mutate({ generate: true, reviewed: preview })
      }} />
    </>}
  </Panel>
}

function Observation({session,row,rows}:{session:Session;row:Row;rows:Row[]}) {
  const [other,compare]=useState('')
  const [delta,setDelta]=useState<unknown>()
  const [busy,setBusy]=useState(false)
  const [paths,setPaths]=useState('')
  const [report,setReport]=useState<unknown>()
  const [error,setError]=useState('')
  const path='/observations/'+row.id
  const query = useQuery({ queryKey: keys.paired(session.project, 'media', path),
    queryFn: ({ signal }) => api<Measurement>(session, path, undefined, signal) })
  const data = query.data
  return <section className="card"><h2>{row.profile?.policy} · {row.profile?.state}</h2>
    {query.error ? <ErrorNotice error={query.error} onRetry={() => void query.refetch()} /> : query.isPending ? <Loading>Reading the observation…</Loading> : null}
    <code>{row.scope?.checkpoint}</code>
    <label>Compare another state or viewport<select disabled={busy} value={other} onChange={e=>{compare(e.target.value);setDelta(undefined)}}>
      <option value="">Single capture</option>{rows.filter(r=>r.id!==row.id).map(r=><option key={r.id} value={r.id}>{r.profile?.width} × {r.profile?.height} · {r.profile?.state} · {r.id.slice(0,8)}</option>)}</select></label>
    <div className="media-pair"><img alt="Selected observation" src={base(session)+path+'/image'}/>
      {other && <img alt="Comparison observation" src={base(session)+'/observations/'+other+'/image'}/>}</div>
    {other && <button disabled={busy} onClick={async()=>{
      setBusy(true);setError('')
      try{setDelta(await api(session,path+'/compare',{other}))}catch(e){setError(message(e))}finally{setBusy(false)}
    }}>Compare target and geometry</button>}
    {delta!==undefined&&<pre>{pretty(delta)}</pre>}
    {data && <><h3>{data.coherent?'Stable capture':'Diagnostic or unstable capture'}</h3>
      <p>Changed pixels · {data.pixel.changed??'No comparable reference'}</p>
      <p>Approved predicate · {data.specification.matched===null?'Unresolved':data.specification.matched?'Satisfied':'Violated'}</p>
      <div className="media-props">{Object.entries(data.browser).map(([name,value])=><div key={name}>{name}<strong>{value===null?'Unverified':String(value)}</strong></div>)}</div>
      <p className="note">Interpretation · {data.semantic}. Functional guards and owner acceptance remain separate.</p></>}
    <label>Candidate CSS or component paths, one per line<textarea rows={3} value={paths} onChange={e=>setPaths(e.target.value)}/></label>
    <button disabled={!paths.trim()} onClick={async()=>{try { setReport(await api(session,path+'/debug',{paths:paths.trim().split('\n')})) } catch(e){setError(message(e))}}}>Inspect hypotheses</button>
    {report!==undefined && <pre>{pretty(report)}</pre>}{error && <p role="alert">{error}</p>}</section>
}

const example={snapshot:'',strategy:'diagnostic',job:{recipe:'browser_scenario',output_bytes:393216,scenario:{
  actions:[{id:'login',kind:'fixture_login'},{id:'items',kind:'dom',locator:{by:'role',role:'link',name:'Items'}}],
  visual:{width:390,height:844,dsf:1,state:'dashboard',target:'items',policy:'native'}}}}
type Compiled={coverage:{predicates:object[]};plan?:string;parent?:string;check?:object;guards?:object[]}
function Planner({session}:{session:Session}) {
  const { snapshotId } = useProject()
  const [draft,setDraft] = useDraft('coverage/' + snapshotId, pretty({ ...example, snapshot: snapshotId }))
  const [cases,setCases]=useState<Compiled[]>([])
  const [result,setResult]=useState<unknown>()
  const [error,setError]=useState('')
  return <details><summary>Prepare diagnostic or verification coverage</summary>
    <p>Enter a snapshot and frozen scenario. For editing, include the parent Plan, strategy, reference, predicate and adjacent native guards. Add each required viewport before publishing.</p>
    <label>Case definition<textarea rows={14} value={draft} onChange={e=>setDraft(e.target.value)}/></label>
    <div className="obs-line"><button onClick={async()=>{try {
      const item=await api<Compiled>(session,'/compile',JSON.parse(draft))
      const identity=Object.entries(item.coverage).filter(([key])=>key!=='predicates')
      if(cases.some(c=>c.plan!==item.plan||c.parent!==item.parent||!item.plan||identity.some(([k,v])=>Reflect.get(c.coverage,k)!==v))) throw Error('Choose one strategy and snapshot per manifest.')
      setCases(old=>[...old,item]);setError('');setResult(undefined)
    }catch(e){setError(message(e))}}}>Add reviewed case</button>
    <button className="disclosure" onClick={()=>{setCases([]);setResult(undefined);setError('')}}>Clear cases</button></div>
    {cases.length>0 && <><pre>{pretty(cases)}</pre><button onClick={async()=>{try {
      const {plan,parent,coverage}=cases[0]
      setResult(await api(session,'/coverage',{plan,parent,coverage:{...coverage,predicates:cases.flatMap(c=>c.coverage.predicates)}}));setError('')
    }catch(e){setError(message(e))}}}>Publish for strategy review</button></>}
    {result!==undefined&&<><pre>{pretty(result)}</pre><p>Review and approve the named strategy before creating a Build. Diagnostics require empty write scope.</p></>}
    {error&&<p role="alert">{error}</p>}</details>
}
