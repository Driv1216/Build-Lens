import { useState } from 'react'

type Submit = (action: string, body: object) => void
type Signal = {caseId: string; query: string; expected: string; forbidden: string; stratum: string; cluster: string; provenance: string}
const blank = (): Signal => ({caseId:'',query:'',expected:'',forbidden:'',stratum:'',cluster:'',provenance:''})
const fingerprint = '[0-9a-f]{64}'
const items = (s: string) => s.split(/[,\s]+/).map(x => x.trim()).filter(Boolean)

export function RevisionForm({send}: {send: Submit}) {
  const [cases, setCases] = useState([blank()])
  const [message, setMessage] = useState('')
  const fields: [keyof Signal, string][] = [['caseId','Case identifier'],['query','Local query'],['expected','Relevant chunk IDs, in reference order'],['forbidden','Forbidden chunk IDs (optional)'],['cluster','Independent cluster'],['stratum','Stratum'],['provenance','Evidence digest (SHA-256)']]
  return <details>
    <summary>Design a local benchmark</summary>
    <form onSubmit={event => {
      event.preventDefault()
      const form = new FormData(event.currentTarget)
      if (new Set(cases.map(c => c.caseId)).size !== cases.length) {
        setMessage('Each case needs its own identifier.')
        return
      }
      setMessage('')
      send('datasets', {name:form.get('name'), family:form.get('family'), split:form.get('split'), rubric:form.get('rubric'),
        cases:cases.map(c => ({name:c.caseId, cluster:c.cluster, stratum:c.stratum, provenance:c.provenance,
          snapshot:form.get('snapshot'), query:c.query, oracle:{required:items(c.expected), forbidden:items(c.forbidden)}}))})
    }}>
      <label>Revision name<input name="name" required /></label>
      <div className="obs-fields">
        <label>Capability<select name="family">{['retrieval','ranking','context'].map(k => <option key={k}>{k}</option>)}</select></label>
        <label>Split<select name="split">{['development','calibration','holdout','regression'].map(k => <option key={k}>{k}</option>)}</select></label>
      </div>
      <label>Project snapshot ID<input name="snapshot" required /></label>
      <label>Rubric digest (SHA-256)<input name="rubric" pattern={fingerprint} required /></label>
      {cases.map((c,i) => <section key={i}><h3>Case {i+1}</h3>
        <div className="obs-fields">{fields.map(([key,label]) => <label key={key}>{label}
          <input value={c[key]} required={key !== 'forbidden'} pattern={key === 'provenance' ? fingerprint : undefined}
            onChange={e => setCases(cases.map((r,j) => i === j ? {...r, [key]:e.target.value} : r))} />
        </label>)}</div>
        {cases.length > 1 && <button type="button" onClick={() => setCases(cases.filter((_,j) => j!==i))}>Remove case</button>}
      </section>)}
      {message && <p role="alert">{message}</p>}
      <div className="obs-line"><button type="button" disabled={cases.length >= 128} onClick={() => setCases([...cases,blank()])}>Add case</button>
        <button>Freeze revision</button></div>
    </form>
  </details>
}

export function Registration({send, id, replay, family, regression}: {send: Submit; id: string; replay: string[]; family?: string; regression: boolean}) {
  const [paired, setPaired] = useState(true)
  const [request] = useState(() => crypto.randomUUID())
  const names = replay.length ? replay : paired ? ['baseline','candidate'] : ['baseline']
  return <details>
    <summary>Register an experiment</summary>
    <form onSubmit={event => {
      event.preventDefault()
      const f = new FormData(event.currentTarget)
      const arms = names.map((name,i) => replay.length ? {name} : {name, mode:f.get('mode'+i),ranking:f.get('ranking'+i) || 'retrieval_order'})
      send('register',{dataset:id,request,arms,relevance_threshold:f.get('threshold') ? Number(f.get('threshold')) : null,environment:f.get('environment'),cutoff:Number(f.get('cutoff')),
        repeats:replay.length ? 1 : Number(f.get('repeats')),margin:Number(f.get('margin')),seed:Number(f.get('seed'))})
    }}>
      {replay.length ? <p>Retained evidence · {names.join(' vs ')} · one scoring pass per arm</p> : <>
        <label><input type="checkbox" checked={paired} onChange={e=>setPaired(e.target.checked)} /> Paired comparison</label>
        {names.map((name,i) => <div key={name} className="obs-fields"><label>{name} retrieval
          <select name={'mode'+i} defaultValue={i ? 'hybrid':'lexical'}>
            {['exact','lexical','hybrid','semantic'].map(k=><option key={k}>{k}</option>)}
          </select>
        </label>
        {family !== 'retrieval' && <label>{name} ranking<select name={'ranking'+i}><option>retrieval_order</option><option>local_cross_encoder</option></select></label>}</div>)}
        {family === 'retrieval' && <label>Optional local relevance threshold<input type="number" name="threshold" step="any" /></label>}
        <label>Repeated trials<input name="repeats" type="number" min={1} max={20} defaultValue={1} required /></label>
      </>}
      <label>Environment digest (SHA-256)<input name="environment" required pattern={fingerprint} /></label>
      <div className="obs-fields">
        <label>Cutoff<input type="number" name="cutoff" min={1} max={50} defaultValue={regression ? 50:10} readOnly={regression} required /></label>
        <label>Noninferiority margin<input type="number" name="margin" min={0} max={0.25} step={0.001} defaultValue={0.02} required /></label>
        <label>Order seed<input type="number" name="seed" min={0} max={2147483647} defaultValue={29} required /></label>
      </div>
      <button>Freeze trial matrix</button>
    </form>
  </details>
}

type Arm = {counts:Record<string,number>;any_pass:number|null;all_pass:number|null;cluster_count:number;zero_failure_upper_95:number|null}
type Report = {decision:string; expected:number; unresolved:number; arms: Record<string,Arm>; paired_clusters:number; delta:number|null;ci95:number[]|null;qualification:string}
const percentage = (n:number|null) => n === null ? '—' : (100*n).toFixed(1)+'%'

export function Comparison({value}: {value: unknown}) {
  if (!value || typeof value !== 'object' || !('decision' in value) || !('arms' in value)) return null
  const report = value as Report
  return <section className="obs-compare">
    <h2>{report.decision}</h2>
    <p>{report.expected} trial slots · {report.unresolved} unresolved · {report.paired_clusters} paired clusters</p>
    <div className="obs-fields">{Object.entries(report.arms).map(([name,arm]) => <article key={name}>
      <h3>{name}</h3>
      {Object.entries(arm.counts).map(([label,n]) => <div key={label}>{label} · {n}</div>)}
      <p>Any trial passed · {percentage(arm.any_pass)}<br/>Every trial passed · {percentage(arm.all_pass)}</p>
      {arm.zero_failure_upper_95 !== null && <p>95% upper failure bound · {percentage(arm.zero_failure_upper_95)}</p>}
    </article>)}</div>
    {report.delta !== null && <p>Mean difference · {(report.delta*100).toFixed(2)} percentage points
      {report.ci95 && ' · 95% interval '+report.ci95.map(n => (n*100).toFixed(2)).join(' to ')}</p>}
    <p className="note">{report.qualification}</p>
  </section>
}
