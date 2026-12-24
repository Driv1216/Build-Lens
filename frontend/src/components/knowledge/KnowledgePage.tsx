import { useMutation, useQuery } from '@tanstack/react-query'
import { keys } from '../../api/keys'
import { useDraft } from '../../session/context'
import { ApprovalSheet, Button, ErrorNotice, Loading, TextField } from '../../ui'
import { WriteError } from '../operator/parts'
import { routeScope } from '../operator/route'
import { useState } from 'react'
import { Link, useSearchParams } from 'react-router'
import { operatorRequest } from '../../api/operator'
import type { OperatorSession } from '../../api/build'
import { useProject } from '../../project/context'
import { pageHref } from '../../routes'
import { SessionGate } from '../../session/SessionGate'
import { Page } from '../../shell/Page'
import './knowledge.css'

type Source = { kind: string; id: string; parent?: string | null; snapshot?: string; step?: number }
type Atom = { subject: string; predicate: string; value: string; scope: string; negative: boolean }
type Witness = { ref: Source; excerpt: string; facts: Atom[]; limits: string[]; root: string }
type Assessment = { claim: string; assessment: { status: string; root_count: number; limits: string[] } }
type Entry = { entry: string; head: string; status: string; fresh: boolean; effective_at: string; reason: string; generation: number
  item: { text: string; anchor: string; snapshot: string; claim: string; category: string; share: boolean } }
type Step = { authenticated?: boolean; assertions?: {text:string;classification:string;citations:string[]}[]; obligations?: {obligation:string;outcome:string;reason:string}[]; snapshot?: string; tasks?: {id:string;title:string;depends:string[]}[]; title: string; summary: string; ref: Source; recorded_rationale?: string; before?: string; checkpoint?: string
  recorded_status?: string; limits?: string[]; at?: string; changes?: string[]; tradeoffs?: string[]; refuter?: string }
type Trace = { explanations?: (Lesson & {focus:number;depth:string;evidence:{index:number;step?:number}[]})[]; manifest: string; timeline: Step[]; links: Source[]; gaps: string[]; qualification: string }
type Comparison = { walkthrough: {operation:string;before:number[]|null;after:number[]|null;questions:string[]}[]; before: string; after: string; diff: string; paths: string[]; path: string }
type Root = Source & { at: string }
type Preview = { route?: unknown; attempt: string; confirmation: string; exact: string }
type Lesson = { interpretation: { explanation: string; citations: number[]; relationship: string; caveat: string; comprehension_question: string } }
type Props = { session: OperatorSession }
const labels: Record<string,string> = { claims: 'Claims', memory: 'Memory', explain: 'Explain' }

function useOperation() {
  const action = useMutation({ mutationFn: (work: () => Promise<void>) => work() })
  return { busy: action.isPending, perform: action.mutate, notice: action.isPending
    ? <Loading>Checking retained evidence…</Loading> : <WriteError error={action.error} /> }
}

function Details({ label, value }: { label: string; value: unknown }) {
  return <details><summary>{label}</summary><pre>{JSON.stringify(value,null,2)}</pre></details>
}

function Teacher({ session, target, title }: Props & { target: object; title: string }) {
  const [question,setQuestion] = useDraft('teach/' + JSON.stringify(target))
  const [depth,setDepth] = useState('engineering')
  const [reviewing, setReviewing] = useState(false)
  const [preview,setPreview] = useState<Preview>()
  const [lesson,setLesson] = useState<Lesson['interpretation']>()
  const { busy,perform,notice } = useOperation()
  function reset() { setReviewing(false); setLesson(undefined); setPreview(undefined) }
  return <section className="card">
    <h2>{title}</h2>
    <p className="note">Optional model interpretation · No provider request until you approve the exact preview.</p>
    <form onSubmit={e => { e.preventDefault(); void perform(async () => {
      reset()
      setPreview(await operatorRequest(session,'knowledge/teach',{ body: { ...target, question, depth } }))
    }) }}>
      <label>Question<textarea required minLength={2} maxLength={1500} disabled={busy} value={question} onChange={e => { reset(); setQuestion(e.target.value) }} /></label>
      <label>Depth<select disabled={busy} value={depth} onChange={e => { reset(); setDepth(e.target.value) }}>
        <option value="overview">Overview</option><option value="engineering">Engineering walkthrough</option><option value="algorithm">Algorithm and invariants</option>
      </select></label>
      <button disabled={busy}>Preview exact request</button>
    </form>
    {notice}
    {preview && <><h3>Provider request</h3><pre>{preview.exact}</pre>
      {!lesson && <Button disabled={busy} onClick={() => setReviewing(true)}>Review model request</Button>}
      <ApprovalSheet request={reviewing ? {
        title: 'Send this teaching request', digest: preview.confirmation,
        effect: <p>Send the displayed evidence and question to the model once.</p>,
        scope: [...routeScope(preview.route), { label: 'Exact request', value: <pre>{preview.exact}</pre> }],
        notProven: ['The model can misinterpret the evidence. Check its citations.'],
      } : null} busy={busy} onClose={() => setReviewing(false)} approveLabel="Approve once and send" onApprove={() => perform(async () => {
        setReviewing(false)
        const { attempt, confirmation } = preview
        setPreview(undefined)
        const result = await operatorRequest<Lesson>(session,'knowledge/teach', { body: { ...target,question,depth,attempt,confirmation } })
        setLesson(result.interpretation)
        setPreview(preview)
      })} /></>}
    {lesson && <article className="interpretation"><p className="eyebrow">Model interpretation · {lesson.relationship}</p>
      <p>{lesson.explanation}</p><p>Observations {lesson.citations.join(', ')} · {lesson.caveat}</p>
      <h3>Check your understanding</h3><p>{lesson.comprehension_question}</p>
      <button onClick={() => { setQuestion(lesson.comprehension_question); reset() }}>Explore this question</button>
    </article>}
  </section>
}

function Claims({session}:Props) {
  const { snapshotId: snapshot } = useProject()
  const [query,setQuery] = useDraft('claim-query')
  const history = useQuery({
    queryKey: keys.paired(session.project, 'knowledge', 'claims'), enabled: false,
    queryFn: ({ signal }) => operatorRequest<{id:string;text:string;at:string}[]>(session, 'knowledge/claims', { signal }),
  })
  const retained = history.data ?? []
  const [prior,setPrior] = useState<{freshness:string;assessment:{status:string};original:{status:string}}>()
  const [sources,setSources] = useState<Witness[]>([])
  const [selected,setSelected] = useState<{ w: Witness; atom: Atom }>()
  const [result,setResult] = useState<Assessment>()
  const [saved,setSaved] = useState<Entry>()
  const [extra,setExtra] = useState<{ w:Witness;atom:Atom }[]>([])
  const [join,setJoin] = useState('all')
  const {busy,perform,notice} = useOperation()
  function clear() { setExtra([]); setSources([]); setSelected(undefined); setResult(undefined); setSaved(undefined) }
  const claim = selected && [selected.atom.subject, selected.atom.negative ? 'does not' : '', selected.atom.predicate, selected.atom.value].filter(Boolean).join(' ')
  return <>
    <section className="card">
      <h2>Find a repository observation</h2>
      <Button busy={history.isFetching} onClick={() => void history.refetch()}>Browse recent claims</Button>
      {history.error ? <ErrorNotice error={history.error} /> : history.data && !retained.length ? <p>No retained claims.</p> : null}
      {retained.length>0 && <label>Revalidate a claim<select value="" disabled={busy} onChange={e => {
        const id=e.target.value
        void perform(async () => { setPrior(undefined); setPrior(await operatorRequest(session,'knowledge/claims/'+id)) })
      }}><option value="" disabled>Choose a retained statement</option>
        {retained.map(c => <option key={c.id} value={c.id}>{c.text} · {new Date(c.at).toLocaleString()}</option>)}
      </select></label>}
      {prior && <article><strong>{prior.original.status} → {prior.assessment.status}</strong> · evidence {prior.freshness}
        <Details label="Prior and current assessments" value={prior} /></article>}
      <form onSubmit={e => { e.preventDefault(); clear(); void perform(async () => {
        const records = await operatorRequest<Witness[]>(session,'knowledge/search', { body: {snapshot,query} })
        if (!records.length) throw new Error('No matching observations. Absence is unproven.')
        setSources(records)
      }) }}>
        {!snapshot && <p>Choose a snapshot before looking for evidence.</p>}
        <TextField label="Symbol or file" required maxLength={240} disabled={busy} value={query} onChange={e => { clear(); setQuery(e.target.value) }} />
        <Button type="submit" variant="primary" disabled={!snapshot || busy}>Find evidence</Button>
      </form>{notice}
      {sources.map(w => <article key={w.ref.id}><strong>{w.excerpt}</strong>
        {w.facts.map(atom => <p key={atom.predicate}><button className="disclosure" disabled={busy} onClick={() => { setSelected({w,atom}); setExtra([]); setResult(undefined); setSaved(undefined) }}>{atom.predicate} · {atom.value}</button></p>)}
      </article>)}
    </section>
    {selected && <section className="card">
      <p className="eyebrow">Structured proposition · snapshot only</p>
      <h2>{claim}</h2>
      {extra.map(({atom},i) => <p key={i}>{join==='all'?'AND':'OR'} {atom.subject} {atom.predicate} {atom.value}</p>)}
      {extra.length>0 && <button className="disclosure" disabled={busy} onClick={() => {setExtra([]);setResult(undefined);setSaved(undefined)}}>Remove additional premises</button>}
      {sources.length>1 && <details><summary>Combine observations</summary>
        <label>Require<select value={join} disabled={busy} onChange={e => {setJoin(e.target.value);setResult(undefined);setSaved(undefined)}}>
          <option value="all">All premises</option><option value="any">Any premise</option>
        </select></label>
        {sources.filter(w => w.ref.id!==selected.w.ref.id && !extra.some(x => x.w.ref.id===w.ref.id)).map(w =>
          <button key={w.ref.id} className="disclosure" disabled={busy || extra.length>=7 || !w.facts.length} onClick={() => {setExtra([...extra,{w,atom:w.facts[0]}]);setResult(undefined);setSaved(undefined)}}>Add {w.excerpt}</button>)}
      </details>}
      <form onSubmit={e => { e.preventDefault(); void perform(async () => {
        const atoms = [selected,...extra].map(x => x.atom)
        const text = [claim,...extra.map(({atom}) => [atom.subject,atom.predicate,atom.value].join(' '))].join(join==='all'?' AND ':' OR ')
        setResult(await operatorRequest(session,'knowledge/claims', { body: {statement:{ text, alternatives:join==='all'?[atoms]:atoms.map(a => [a]) },evidence:[selected,...extra].map(x => x.w.ref)} }))
      }) }}>
        <label>Expected value<input required disabled={busy} value={selected.atom.value} onChange={e => {
          setSelected({...selected,atom:{...selected.atom,value:e.target.value}}); setResult(undefined); setSaved(undefined)
        }} /></label>
        <label><input type="checkbox" disabled={busy} checked={selected.atom.negative} onChange={e => { setSelected({...selected,atom:{...selected.atom,negative:e.target.checked}}); setResult(undefined); setSaved(undefined) }} /> Test the negative</label>
        <button disabled={busy}>Assess and retain</button>
      </form>
      {result && <article><h2>{result.assessment.status} · {result.assessment.root_count} evidence root</h2>
        <p>Applies to the selected predicates and snapshot. Evidence roots may be correlated.</p>
        <p>Claim <code>{result.claim}</code></p>
        <Details label="Inspect support, contradiction and provenance" value={result} />
        {result.assessment.status==='established' && !saved && <form onSubmit={e => {
          e.preventDefault()
          const data = new FormData(e.currentTarget)
          void perform(async () => setSaved(await operatorRequest(session,'knowledge/memory', { body: { claim:result.claim,snapshot,text:data.get('text'),category:data.get('category'),anchor:data.get('anchor'),share:data.has('share') } })))
        }}>
          <label>Memory type<select name="category">{['lesson','decision','convention','failed_attempt','recurrence','completed_work'].map(c => <option key={c} value={c}>{c.replaceAll('_',' ')}</option>)}</select></label>
          <label>Relevant file or term<input name="anchor" minLength={2} required defaultValue={selected.atom.subject} /></label>
          <label>Interpretation or advice<textarea name="text" minLength={5} maxLength={1200} required /></label>
          <label><input name="share" type="checkbox" /> Allow this text in project previews and approved model requests</label>
          <button disabled={busy}>Save for review</button>
        </form>}
        {saved && <Link to={pageHref(session.project, 'memory')}>Open {saved.status} memory</Link>}
      </article>}
    </section>}
    {result && <Teacher key={result.claim} session={session} target={{claim:result.claim}} title="Examine the wording" />}
    {snapshot && <Teacher key={snapshot} session={session} target={{snapshot}} title="Ask with project memory" />}
  </>
}

function Memory({session}: Props) {
  const [filter, setFilter] = useState('')
  const [details,setDetails] = useState<unknown>()
  const [q,setQ] = useDraft('memory-search')
  const {busy,perform,notice} = useOperation()
  const memory = useQuery({
    queryKey: keys.paired(session.project, 'memory', filter),
    queryFn: ({ signal }) => operatorRequest<Entry[]>(session, 'knowledge/memory', { signal, query: { q: filter || undefined } }),
  })
  const rows = memory.data ?? []
  const refresh = async () => {
    if (!q.trim()) await operatorRequest(session, 'knowledge/memory/refresh', { body: {} })
    setDetails(undefined)
    if (q.trim() === filter) await memory.refetch()
    else setFilter(q.trim())
  }
  return <>
    <section className="card"><h2>Recall engineering advice</h2>
      <p>History remains visible after rejection or supersession. Only shared, eligible advice can enter a request.</p>
      <form onSubmit={e => { e.preventDefault(); void perform(refresh) }}><label>Search by topic<input value={q} onChange={e => setQ(e.target.value)} /></label><button disabled={busy}>Load memory</button></form>
      {notice}
      {memory.error ? <ErrorNotice error={memory.error} onRetry={() => void memory.refetch()} /> : memory.isPending
        ? <Loading>Loading memory…</Loading> : !rows.length ? <p>No matching memory entries.</p> : null}
      {details !== undefined && <Details label="Inspect history or assessment" value={details} />}
    </section>
    {rows.map(row => <article key={row.head} className="card"><p className="eyebrow">{row.item.category} · {row.status} · {row.fresh ? 'Evidence unchanged' : 'Recheck required'}</p>
      <h2>{row.item.text}</h2><p>{row.item.anchor} · version {row.generation} · {row.item.share ? 'Project previews' : 'Private'}</p>
      <p className="note">{row.reason} · {new Date(row.effective_at).toLocaleString()}</p>
      <button disabled={busy} className="disclosure" onClick={() => void perform(async () => setDetails(await operatorRequest(session,'knowledge/claims/'+row.item.claim)))}>Evidence</button>
      <button disabled={busy} className="disclosure" onClick={() => void perform(async () => setDetails(await operatorRequest(session,'knowledge/memory/'+row.entry)))}>Version history</button>
      {!['superseded','retired','rejected'].includes(row.status) && <form onSubmit={e => {
        e.preventDefault()
        const data=new FormData(e.currentTarget)
        void perform(async () => {
          await operatorRequest(session,'knowledge/memory/'+row.entry, { body: {head:row.head,action:data.get('action'),reason:data.get('reason'),target:data.get('target')||null} })
          await refresh()
        })
      }}>
        <label>Review<select name="action" required defaultValue=""><option value="">Choose a decision</option>{['accept','reject','retire','conflict','supersede'].map(a => <option key={a}>{a}</option>)}</select></label>
        <label>Related entry for conflict or supersession<select name="target"><option value="">None</option>{rows.filter(other => other.entry!==row.entry && other.item.anchor===row.item.anchor).map(other => <option key={other.entry} value={other.entry}>{other.item.text}</option>)}</select></label>
        <label>Owner rationale<input name="reason" required maxLength={500} /></label>
        <button disabled={busy}>Record review</button>
      </form>}
    </article>)}
  </>
}

function Explain({session}: Props) {
  const [params] = useSearchParams()
  const [runs,setRuns] = useState<Root[]>([])
  const [trace,setTrace] = useState<Trace>()
  const [focus,setFocus] = useState(0)
  const [diff,setDiff] = useState<Comparison>()
  const [observed,setObserved]=useState<Witness>()
  const [includeCode,setIncludeCode] = useState(false)
  const [mode,setMode] = useState('engineering')
  const snapshot = trace?.timeline.find(s => s.snapshot)?.snapshot
  const [offset,setOffset] = useState(0)
  const {busy,perform,notice} = useOperation()
  const step=trace?.timeline[focus]
  function move(index:number) { setFocus(index); setObserved(undefined); setDiff(undefined); setIncludeCode(false) }
  function open({kind,id,parent}:Source) {
    void perform(async () => { setTrace(undefined); move(0); setTrace(await operatorRequest(session,'knowledge/trace', { body: {kind,id,parent} })) })
  }
  function compare(path?:string) {
    setIncludeCode(false)
    void perform(async () => setDiff(await operatorRequest(session,'knowledge/diff', { body: {manifest:trace?.manifest,focus,path} })))
  }
  const run=params.get('run')
  return <>
    <section className="card">
      <h2>Reconstruct retained work</h2>
      <p>Choose a recorded investigation, revision, Build, workflow or verification.</p>
      {run && <button disabled={busy} onClick={() => open({kind:params.get('kind') || 'build',id:run,parent:params.get('parent')})}>Open linked run</button>}
      <button className="disclosure" disabled={busy} onClick={() => void perform(async () => {
        const page=await operatorRequest<Root[]>(session,'knowledge/runs?offset='+offset)
        if (!page.length) throw new Error('No further retained work.')
        setRuns(page); setOffset(offset+20)
      })}>{offset ? 'Older runs' : 'Browse history'}</button>
      {runs.length>0 && <label>Retained work<select disabled={busy} value="" onChange={e => open(runs[Number(e.target.value)])}>
        <option value="" disabled>Choose a run</option>{runs.map((r,i) => <option key={r.kind+r.id} value={i}>{r.kind} · {new Date(r.at).toLocaleString()} · {r.id.slice(0,8)}</option>)}
      </select></label>}
      {notice}
    </section>
    {trace && step && <>
      <p>{trace.qualification}</p>
      {trace.gaps.map((g,i) => <p className="notice notice-warn" key={i}>{g}</p>)}
      {snapshot && <nav className="row" aria-label="Snapshot context">
        <Link to={pageHref(session.project, 'architecture', { snapshot })}>Architecture at this snapshot</Link>
        <Link to={pageHref(session.project, 'flows', { snapshot })}>Trace a flow</Link>
        <Link to={pageHref(session.project, 'claims', { snapshot })}>Check a premise</Link>
      </nav>}
      <label>Walkthrough depth<select value={mode} onChange={e => setMode(e.target.value)}>
        <option value="overview">Overview</option><option value="engineering">Engineering</option><option value="algorithm">Algorithm</option>
      </select></label>
      <div className="learning-grid">
        <nav aria-label="Engineering steps">
          {trace.timeline.map((s,i) => <button className="disclosure" key={i} disabled={busy} aria-current={i===focus?'step':undefined} onClick={() => move(i)}>{i+1} · {s.title}</button>)}
        </nav>
        <article className="card">
          <p className="eyebrow">{step.ref.kind} · {focus+1} / {trace.timeline.length}</p>
          <h2>{step.title}</h2><p>{step.summary}</p>
          {step.at && <time>{new Date(step.at).toLocaleString()}</time>}
          {step.recorded_rationale ? <blockquote><strong>Recorded rationale</strong><p>{step.recorded_rationale}</p></blockquote> : <p className="note">No rationale recorded for this step.</p>}
          {step.refuter && <p>What could refute it · {step.refuter}</p>}
          {mode!=='overview' && step.tasks?.map(t => <p key={t.id}><strong>{t.title}</strong> · {t.depends.length ? 'Requires '+t.depends.join(', ') : 'No recorded prerequisites'}</p>)}
          {mode!=='overview' && step.changes?.map((c,i) => <p key={i}>Proposed change · {c}</p>)}
          {step.tradeoffs?.map((t,i) => <p key={i}>Tradeoff · {t}</p>)}
          {step.recorded_status && <p>Retained verification report · {step.recorded_status}</p>}
          {step.limits?.map((l,i) => <p key={i} className="notice notice-warn">{l.replaceAll('_',' ')}</p>)}
          {step.assertions?.map((a,i) => <p key={i}><strong>{a.classification}</strong> · {a.text}</p>)}
          {step.obligations?.map(o => <p key={o.obligation}><strong>{step.authenticated ? 'Reauthenticated' : 'Recorded only'}</strong> · {o.obligation} · {o.outcome} · {o.reason.replaceAll('_',' ')}</p>)}
          <Details label="Native record and evidence" value={step} />
          <button className="disclosure" disabled={busy} onClick={() => void perform(async () => {
            const view=await operatorRequest<{evidence:Witness[]}>(session,'knowledge/claims', { body: {evidence:[step.ref]} })
            setObserved(view.evidence[0])
          })}>Inspect observed facts</button>
          {observed && <><p>{observed.excerpt}</p>{observed.facts.map((a,i) => <p key={i}><code>{a.subject}</code> {a.predicate} · {a.value}</p>)}
            <Details label="Scope and provenance" value={observed}/></>}
          {trace.explanations?.filter(e => e.focus===focus).map((e,i) => <details key={i}>
            <summary>Retained model interpretation · {e.depth}</summary>
            <p>{e.interpretation.explanation}</p><p>{e.interpretation.caveat}</p>
            {e.evidence.map(c => c.step!=null && <button key={c.index} disabled={busy} onClick={() => move(c.step!)}>View step {c.step+1}</button>)}
          </details>)}
          {step.before && <button disabled={busy} onClick={() => compare()}>Compare published checkpoints</button>}
          <p><button className="disclosure" disabled={busy || !focus} onClick={() => move(focus-1)}>Previous</button>
            <button className="disclosure" disabled={busy || focus===trace.timeline.length-1} onClick={() => move(focus+1)}>Next</button></p>
        </article>
      </div>
      {diff && <section className="card">
        <label>Changed file<select disabled={busy} value={diff.path} onChange={e => compare(e.target.value)}>{diff.paths.map(p => <option key={p}>{p}</option>)}</select></label>
        {mode!=='overview' && diff.walkthrough.map((h,i) => <article key={i}>
          <h3>{h.operation} · {h.before?.join('–') ?? 'new'} → {h.after?.join('–') ?? 'removed'}</h3>
          {mode==='algorithm' && <><p className="eyebrow">Study questions based on the changed lines</p>
            {h.questions.map(q => <p key={q}>{q}</p>)}<p className="note">These prompts describe possible behavior. Execution requires separate evidence.</p></>}
        </article>)}
        <div className="code-pair"><div><h3>Before</h3><pre>{diff.before}</pre></div><div><h3>After</h3><pre>{diff.after}</pre></div></div>
        <label><input type="checkbox" checked={includeCode} onChange={e => setIncludeCode(e.target.checked)} /> Include this diff in the next model preview</label>
        <details><summary>Unified diff</summary><pre>{diff.diff}</pre></details>
      </section>}
      <Teacher key={trace.manifest+focus+(includeCode ? diff?.path : "")} target={{manifest:trace.manifest,focus,path:includeCode ? diff?.path : undefined}} session={session} title="Ask about this step" />
      {trace.links.map(r => <button className="disclosure" key={r.kind+r.id} disabled={busy} onClick={() => open(r)}>Related {r.kind} · {r.id.slice(0,8)}</button>)}
    </>}
  </>
}

const descriptions: Record<string, string> = {
  claims: 'Check one statement against the evidence for it and against it.',
  memory: 'Decisions and lessons kept for this project, each with its source and standing.',
  explain: 'Follow what an investigation, plan or Build did, step by step.',
}

export default function KnowledgePage({page}:{page:string}) {
  const { snapshotId } = useProject()
  return <Page title={labels[page]} description={descriptions[page]} className="knowledge">
    <SessionGate>{session => page==='claims' ? <Claims key={snapshotId} session={session}/> : page==='memory' ? <Memory session={session}/> : <Explain session={session}/>}</SessionGate>
  </Page>
}
