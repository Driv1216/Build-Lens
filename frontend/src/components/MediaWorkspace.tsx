import { useEffect, useState } from 'react'
import { Link } from 'react-router'
import { activateSession, currentSession, operatorRequest, revokeSession, type OperatorSession } from '../api/build'
import './observatory.css'
import './media.css'

type Session = OperatorSession
type Row = { id: string; state: string; purpose: string; created: string; profile?: {width: number; height: number; state: string; policy: string}; scope?: {checkpoint: string} }
type Region = {page: number; order: number; text: string; kind: string; box: number[]; links: string[][]}
type Detail = { total: number; page: {width: number; height: number; ocr: string}; regions: Region[]; trace: {stage: string}[] }
type Measurement = {browser: Record<string, boolean | number | null>; coherent: boolean; pixel: {changed: number | null}; specification: {matched: boolean | null}; semantic: string}
type Ref = {id: string; revision: string; page: number; revoked: string | null}
const pretty = (data: unknown) => JSON.stringify(data, null, 2)
const message = (e: unknown) => e instanceof Error ? e.message : 'Operation unavailable'
const api = <T,>(s: Session, path: string, body?: object, signal?: AbortSignal) => operatorRequest<T>(s, 'media' + path, body, signal)
const base = (s: Session) => '/api/v1/projects/' + encodeURIComponent(s.project) + '/media'

export default function MediaWorkspace({visual}: {visual: boolean}) {
  const [session, setSession] = useState<Session>()
  const [code, setCode] = useState('')
  const [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    currentSession(controller.signal).then(s => { if (!controller.signal.aborted) setSession(s) }).catch(() => undefined)
    return () => controller.abort()
  }, [])
  useEffect(() => {
    if (!session) return
    const timer = window.setTimeout(() => setSession(undefined), session.expires_in_seconds * 1000)
    return () => window.clearTimeout(timer)
  }, [session])
  return <main className="obs media">
    <nav><Link to="/">BuildLens</Link><Link to="/artifacts">Artifacts</Link><Link to="/visual">Visual engineering</Link><Link to="/plan">Plans</Link><Link to="/build">Build</Link><Link to="/explain">Explain My AI</Link></nav>
    <div className="eyebrow">Private project evidence</div>
    <h1>{visual ? 'Visual engineering' : 'Artifact library'}</h1>
    <p className="subtitle">{visual ? 'Compare protected observations and inspect candidate source.' : 'Inspect document structure and search supporting evidence.'}</p>
    {!session ? <form className="card" onSubmit={async e => {
      e.preventDefault()
      try { setSession(await activateSession(code.trim())); setCode(''); setError('') } catch (err) { setError(message(err)) }
    }}><label>Project pairing code<input type="password" required autoComplete="off" value={code} onChange={e => setCode(e.target.value)} /></label>
      <button>Connect to project</button></form> : <>
      <div className="obs-line"><code>{session.project}</code><button className="disclosure" onClick={async () => {
        try { await revokeSession(session.csrf); setSession(undefined) } catch (err) { setError(message(err)) }
      }}>End session</button></div>
      <Library session={session} visual={visual} key={session.project+String(visual)} />
    </>}
    {error && <p role="alert">{error}</p>}
  </main>
}

function Library({session, visual}: {session: Session; visual: boolean}) {
  const [rows, setRows] = useState<Row[]>()
  const [refs, setRefs] = useState<Ref[]>([])
  const [selected, select] = useState('')
  const [version, refresh] = useState(0)
  const [error, setError] = useState('')
  useEffect(() => {
    const c = new AbortController()
    Promise.all([api<Row[]>(session, visual ? '/observations' : '', undefined, c.signal), api<Ref[]>(session, '/references', undefined, c.signal)])
      .then(([rows, refs]) => { if (!c.signal.aborted) { setRows(rows); setRefs(refs); setError('') } })
      .catch(e => { if (!c.signal.aborted) setError(message(e)) })
    return () => c.abort()
  }, [session, visual, version])
  const row = rows?.find(r => r.id === selected) ?? rows?.find(r => visual || r.state === 'available')
  const reload = () => refresh(v => v + 1)
  return <>
    {visual ? <Planner session={session} /> : <Upload session={session} done={id => { select(id); reload() }} />}
    {error && <p role="alert">{error}</p>}
    {!visual && rows?.some(r=>r.state==='staged') && <details><summary>Incomplete imports</summary>
      {rows.filter(r=>r.state==='staged').map(r=><button key={r.id} onClick={async()=>{
        try { await api(session,'/artifacts/'+r.id+'/process',{});reload() } catch(e){setError(message(e))}
      }}>Retry processing · {r.id.slice(0,8)}</button>)}
      <button className="disclosure" onClick={async()=>{
        if(!window.confirm('Finish durable publications and discard incomplete staging older than one hour?'))return
        try { await api(session,'/reconcile',{});reload() } catch(e){setError(message(e))}
      }}>Reconcile interrupted imports</button></details>}
    <div className="obs-grid"><aside className="card">
      <div className="section-heading"><h2>{visual ? 'Observations' : 'Revisions'}</h2><button className="disclosure" onClick={reload}>Refresh</button></div>
      {!rows && !error && <p role="status">Loading…</p>}
      {rows?.length === 0 && <p className="note">{visual ? 'A completed protected capture will appear here.' : 'Admit an image or PDF to begin.'}</p>}
      {rows?.map(r => <button key={r.id} disabled={!visual && r.state !== 'available'} onClick={() => select(r.id)} aria-pressed={r.id === row?.id}>
        {r.profile ? r.profile.width + ' × ' + r.profile.height + ' · ' + r.profile.state : r.purpose + ' · ' + r.state}
        <small>{new Date(r.created).toLocaleString()} · {r.id.slice(0,8)}</small></button>)}
      <h3>Approved references</h3>
      {refs.map(ref => <div className="media-ref" key={ref.id}><code>{ref.id}</code><small>Revision {ref.revision.slice(0,8)} · Page {ref.page}</small>
        {ref.revoked ? 'Revoked' : <button className="disclosure" onClick={async () => {
          if (!window.confirm('Revoke this reference for future operations?')) return
          try { await api(session, '/references/' + ref.id + '/revoke', {}); reload() } catch (err) { setError(message(err)) }
        }}>Revoke</button>}</div>)}
    </aside>
    {row && (visual ? <Observation key={row.id} session={session} row={row} rows={rows ?? []} /> :
      <Artifact key={row.id} session={session} row={row} reload={reload} />)}
    </div>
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
  const [detail, setDetail] = useState<Detail>()
  const [active, focus] = useState<Region>()
  const [error,setError] = useState('')
  const [reviewing,setReviewing]=useState(false)
  const [preview,setPreview] = useState<{confirmation:string;intent:object}>()
  const path = '/artifacts/' + row.id
  useEffect(() => {
    const c = new AbortController()
    api<Detail>(session,path+'?page='+page,undefined,c.signal).then(d => { if (!c.signal.aborted) setDetail(d) })
      .catch(e => { if (!c.signal.aborted) setError(message(e)) })
    return () => c.abort()
  },[session,path,page])
  const turn = (n:number) => { setDetail(undefined); focus(undefined); setPreview(undefined); setPage(n) }
  return <section className="card"><code>{row.id}</code>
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
        <button disabled={reviewing} onClick={async () => {
          setReviewing(true)
          try {
            const result = await api<{confirmation:string;intent:object}>(session,'/references',{revision:row.id,page,confirmation:preview?.confirmation})
            if (preview) { setPreview(undefined); reload() } else setPreview(result)
          } catch (e) { setError(message(e)) } finally {setReviewing(false)}
        }}>{preview ? 'Approve this exact page' : 'Review as reference'}</button>
        {preview && <pre>{pretty(preview.intent)}</pre>}
      </div>}
      <Connections key={page+'.'+active?.order} session={session} path={path} active={active}/>
      <Ask key={page} session={session} row={row} page={page}/>
    </>}
    {error && <p role="alert">{error}</p>}
  </section>
}

function Connections({session,path,active}:{session:Session;path:string;active?:Region}) {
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
      void submit('/relationships',{snapshot:form.get('snapshot'),locator:form.get('locator'),
        region:active.page+'.'+active.order,observation:form.get('observation')||null,
        impact:form.get('impact')||null,contradiction:form.has('contradiction')})
    }}>
      <label>Snapshot ID<input name="snapshot" required/></label>
      <label>Source path<input name="locator" required/></label>
      <label>Impact report digest, if available<input name="impact"/></label>
      <label>Observation ID, if available<input name="observation"/></label>
      <label><input type="checkbox" name="contradiction"/> Mark as disputed</label>
      <button disabled={busy}>Link region {active.page}.{active.order}</button>
    </form>}
    {result!==undefined&&<pre>{pretty(result)}</pre>}{error&&<p role="alert">{error}</p>}</details>
}

function Ask({session,row,page}:{session:Session;row:Row;page:number}) {
  const [query,setQuery] = useState('')
  const [result,setResult] = useState<{review:string;plan:object;disclosure:{classification:string};evidence:{items:Region[];missing:string[]};interpretation?:string}>()
  const [review,setReview] = useState<{request:string;review:string}>()
  const [error,setError] = useState('')
  const [busy,setBusy] = useState(false)
  async function submit(generate:boolean, approved=false) {
    setBusy(true); setError('')
    const request=approved ? review?.request : crypto.randomUUID()
    setReview(undefined)
    try {
      const value=await api<NonNullable<typeof result>>(session,'/ask',{ask:{request,operation:generate?'generate':'search',search:{query,revisions:[row.id],image:generate?row.id:null,page},approval:approved?review?.review:null}})
      setResult(value)
      if (generate && !approved && request) setReview({request,review:value.review})
    } catch(e) { setError(message(e)) } finally {setBusy(false)}
  }
  return <><h3>Ask about this artifact</h3>
    <label>Engineering question<input disabled={busy} value={query} onChange={e=>{setQuery(e.target.value);setReview(undefined);setResult(undefined)}}/></label>
    <div className="obs-line"><button disabled={!query.trim()||busy} onClick={()=>submit(false)}>Search locally</button>
      <button className="disclosure" disabled={!query.trim()||busy} onClick={()=>submit(true)}>Preview vision request</button></div>
    {result && <><p>Missing evidence roles · {result.evidence.missing.join(', ')||'None'}</p>
      {result.evidence.items.map((item,i)=><p key={i}>Page {item.page} · {item.text}</p>)}
      {review && <><pre>{pretty(result.plan)}</pre><p>{result.disclosure.classification}</p>
        {result.disclosure.classification==='approval_required' && <button disabled={busy} onClick={()=>submit(true,true)}>Authorize one request with this page</button>}</>}
      {result.interpretation && <p>Model interpretation · {result.interpretation}</p>}</>}
    {error && <p role="alert">{error}</p>}</>
}

function Observation({session,row,rows}:{session:Session;row:Row;rows:Row[]}) {
  const [data,setData]=useState<Measurement>()
  const [other,compare]=useState('')
  const [delta,setDelta]=useState<unknown>()
  const [busy,setBusy]=useState(false)
  const [paths,setPaths]=useState('')
  const [report,setReport]=useState<unknown>()
  const [error,setError]=useState('')
  const path='/observations/'+row.id
  useEffect(()=>{
    const c=new AbortController()
    api<Measurement>(session,path,undefined,c.signal).then(r=>{if(!c.signal.aborted)setData(r)}).catch(e=>{if(!c.signal.aborted)setError(message(e))})
    return ()=>c.abort()
  },[session,path])
  return <section className="card"><h2>{row.profile?.policy} · {row.profile?.state}</h2>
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
  const [draft,setDraft]=useState(pretty(example))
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
