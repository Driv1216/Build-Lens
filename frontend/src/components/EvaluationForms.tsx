import { useProject } from '../project/context'
import { Button, StatusWord, TextField } from '../ui'
import { useState } from 'react'

type Submit = (action: string, body: object) => void
type Signal = {caseId: string; query: string; expected: string; forbidden: string; stratum: string; cluster: string; provenance: string}
const blank = (): Signal => ({caseId:'',query:'',expected:'',forbidden:'',stratum:'',cluster:'',provenance:''})
const fingerprint = '[0-9a-f]{64}'
const items = (s: string) => s.split(/[,\s]+/).map(x => x.trim()).filter(Boolean)

export function RevisionForm({send}: {send: Submit}) {
  const { snapshotId } = useProject()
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
          snapshot:snapshotId, query:c.query, oracle:{required:items(c.expected), forbidden:items(c.forbidden)}}))})
    }}>
      <TextField label="Revision name" name="name" required />
      <div className="obs-fields">
        <label>Capability<select name="family">{['retrieval','ranking','context'].map(k => <option key={k}>{k}</option>)}</select></label>
        <label>Split<select name="split">{['development','calibration','holdout','regression'].map(k => <option key={k}>{k}</option>)}</select></label>
      </div>
      {!snapshotId && <p>Choose a snapshot to freeze this revision.</p>}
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
        <Button type="submit" disabled={!snapshotId}>Freeze revision</Button></div>
    </form>
  </details>
}

type DatasetResolution = {clusters: number; single_trial: number | null; repeated_trials: number | null}
const marginText = (n: number | null | undefined) => n == null ? 'not resolvable' : (100 * n).toFixed(1) + '%'

export function Registration({send, id, replay, family, regression, resolution}: {send: Submit; id: string; replay: string[]; family?: string; regression: boolean; resolution?: DatasetResolution}) {
  const [paired, setPaired] = useState(true)
  const [request] = useState(() => crypto.randomUUID())
  const names = replay.length ? replay : paired ? ['baseline','candidate'] : ['baseline']
  const resolvable = resolution ? (replay.length ? resolution.single_trial : resolution.repeated_trials) : undefined
  return <details>
    <summary>Register an experiment</summary>
    {resolution && <div className="notice" role="status">
      <p className="notice-title">Design resolution · {resolution.clusters} independent {resolution.clusters === 1 ? 'cluster' : 'clusters'}</p>
      <p>Smallest resolvable margin: {marginText(resolution.single_trial)} (single trial){replay.length ? '' : ` · ${marginText(resolution.repeated_trials)} (repeated trials)`}.</p>
      {resolvable === null && <p className="muted">This dataset cannot rule out a noninferiority loss by ties alone.</p>}
    </div>}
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

type Arm = {counts:Record<string,number>;any_pass:number|null;all_pass:number|null;cluster_count:number;zero_failure_upper_95?:number|null}
type MechanicsReport = {
  decision: 'mechanics_only'
  qualification: string
  expected: number
  completed: number
  budget_conserved: number
  budget_exhausted: number
  handoffs_valid: number
  replay_hits: number
  replay_misses: number
}
type PairedReport = {
  decision: 'noninferior' | 'regression' | 'inconclusive' | 'blocked' | 'descriptive' | (string & {})
  reason?: string | null
  estimator?: string | null
  margin?: number | null
  smallest_resolvable_margin?: number | null
  decision_qualifiers?: string[] | null
  expected: number
  unresolved: number
  arms: Record<string, Arm>
  paired_clusters?: number | null
  delta?: number | null
  ci95?: number[] | null
  qualification: string
}
type ExperimentReport = MechanicsReport | PairedReport
const isMechanics = (report: ExperimentReport): report is MechanicsReport => report.decision === 'mechanics_only'
const percentage = (n:number|null|undefined) => n == null ? '—' : (100*n).toFixed(1)+'%'
const marginReportText = (n: number | null | undefined) => n === undefined ? 'not reported' : n === null ? 'not resolvable' : (100 * n).toFixed(1) + '%'
const qualifierText: Record<string, string> = {
  holdout_reused: 'Holdout reused across registrations',
  holdout_overlaps_other_split: 'Holdout overlaps another split',
  legacy_estimator: 'Legacy estimator (cluster-percentile-bootstrap.v0)',
}
const reasonText: Record<string, string> = {
  LOSS_ABOVE_MARGIN_EXCLUDED: 'Loss above margin excluded',
  LOSS_ABOVE_MARGIN_ESTABLISHED: 'Loss above margin established',
  TOO_FEW_CLUSTERS: 'Too few independent clusters',
  INSUFFICIENT_RESOLUTION: 'Insufficient resolution for the registered margin',
  INTERVAL_SPANS_MARGIN: 'Confidence interval spans the margin',
  CRITICAL_FAILURE: 'Critical failure or forbidden violation',
  NOT_AN_INDEPENDENT_HOLDOUT: 'Not an independent holdout',
  SINGLE_ARM: 'Single arm only',
  TRIALS_UNRESOLVED: 'Unresolved trials remain',
}

function MechanicsView({ report }: { report: MechanicsReport }) {
  const counts: [string, number | undefined][] = [
    ['Expected trials', report.expected],
    ['Completed', report.completed],
    ['Budget conserved', report.budget_conserved],
    ['Budget exhausted', report.budget_exhausted],
    ['Handoffs valid', report.handoffs_valid],
    ['Replay hits', report.replay_hits],
    ['Replay misses', report.replay_misses],
  ]
  return <section className="obs-compare">
    <div className="row"><h2>Mechanics only</h2><StatusWord tone="none">Not a quality result</StatusWord></div>
    <p className="notice" role="status"><strong>{report.qualification}</strong></p>
    <div className="obs-fields">
      {counts.map(([label, n]) => <div key={label}>{label} · {n ?? 'not reported'}</div>)}
    </div>
  </section>
}

function PairedView({ report }: { report: PairedReport }) {
  const qualifiers = report.decision_qualifiers
  const reasonLabel = report.reason ? (reasonText[report.reason] ?? report.reason.replaceAll('_', ' ')) : 'not reported'
  return <section className="obs-compare">
    <h2>{report.decision}</h2>
    <p>Reason · {reasonLabel}</p>
    <p>{report.expected} trial slots · {report.unresolved} unresolved · {report.paired_clusters ?? 'not reported'} paired clusters</p>
    <p className="muted">
      Estimator {report.estimator ? <code>{report.estimator}</code> : 'not reported'}
      {' · '}Smallest resolvable margin · {marginReportText(report.smallest_resolvable_margin)}
    </p>
    {qualifiers == null ? (
      <p className="muted">Decision qualifiers · not reported</p>
    ) : qualifiers.length > 0 ? (
      <div className="notice notice-warn" role="status">
        <p className="notice-title">Decision qualifiers</p>
        <ul>{qualifiers.map(q => <li key={q}>{qualifierText[q] ?? q.replaceAll('_', ' ')}</li>)}</ul>
      </div>
    ) : (
      <p className="muted">Decision qualifiers · none</p>
    )}
    <div className="obs-fields">{Object.entries(report.arms).map(([name,arm]) => <article key={name}>
      <h3>{name}</h3>
      {Object.entries(arm.counts).map(([label,n]) => <div key={label}>{label} · {n}</div>)}
      <p>Any trial passed · {percentage(arm.any_pass)}<br/>Every trial passed · {percentage(arm.all_pass)}</p>
      {arm.zero_failure_upper_95 != null && <p>95% upper failure bound · {percentage(arm.zero_failure_upper_95)}</p>}
    </article>)}</div>
    {report.delta != null && <p>Mean difference · {(report.delta*100).toFixed(2)} percentage points
      {report.ci95 && ' · 95% interval '+report.ci95.map(n => (n*100).toFixed(2)).join(' to ')}</p>}
    <p className="note">{report.qualification}</p>
  </section>
}

export function Comparison({value}: {value: unknown}) {
  if (!value || typeof value !== 'object' || !('decision' in value)) return null
  const report = value as ExperimentReport
  if (isMechanics(report)) return <MechanicsView report={report} />
  if (!('arms' in report)) return null
  return <PairedView report={report} />
}
