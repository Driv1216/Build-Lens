import { useState } from 'react'
import { useMutation, useQuery, useQueryClient, type UseQueryResult } from '@tanstack/react-query'
import { ApiError } from '../../api/http'
import { keys } from '../../api/keys'
import { createPlan, executePlan, getEntryHistory, getGenerationConfig, type Citation, type Claim, type EntityDetail, type Entry, type GenerationPlan, type GenerationRun } from '../../api/semantic'
import { useProject } from '../../project/context'
import { ApprovalSheet, AsyncView, Button, ErrorNotice, Panel, StatusWord } from '../../ui'
import { Cite } from '../evidence/Cite'
import { CodeList, Disclosure } from '../evidence/Codes'
import { lineSet } from '../evidence/excerpt'
import { Exhibit } from '../evidence/Exhibit'
import { plural, sentence, when, words } from '../evidence/format'
import { ModelText } from '../evidence/ModelText'
import { useExhibit } from '../evidence/useExhibit'
import { visible } from '../evidence/visible'

const BASIS: Record<Claim['basis_label'], string> = {
  cited: 'Quotes the code', per_documentation: 'Quotes documentation', from_declarations_only: 'Rests on declarations only',
}
type Numbered = { claim: Claim; citation: Citation; number: number; id: string }

/** What a model wrote about this entity, and the controls to ask for a new version. */
export function Interpretation({ detail, entry }: { detail: EntityDetail; entry: UseQueryResult<Entry> }) {
  return <div className="stack">
    <AsyncView query={entry} loading="Loading the interpretation…" errorTitle="The interpretation could not be read.">
      {value => value.interpretation && value.state !== 'absent' ? <Recorded entry={value} detail={detail} />
        : <p>No model has interpreted this entity in this snapshot.</p>}
    </AsyncView>
    <Generate entityKey={detail.entity.entity_key} />
    <Earlier entityKey={detail.entity.entity_key} />
  </div>
}

function Recorded({ entry, detail }: { entry: Entry; detail: EntityDetail }) {
  const { open, show, close } = useExhibit()
  const value = entry.interpretation!
  const supported = value.claims.filter(claim => claim.status === 'cited')
  const against = value.claims.filter(claim => claim.status === 'conflicts_with_fact')
  const numbered = new Map<string, Numbered>()
  for (const claim of [...supported, ...against]) {
    for (const citation of claim.citations) {
      const id = `claim:${claim.ordinal}:${citation.evidence_id}`
      if (!numbered.has(id)) numbered.set(id, { claim, citation, number: numbered.size + 1, id })
    }
  }
  const selected = open ? numbered.get(open) : undefined
  const item = (claim: Claim) => <li key={claim.ordinal}>
    <p>{claim.text === null ? 'Withheld: a quotation no longer matches the stored source.' : visible(claim.text)}</p>
    <p className="statement-meta"><span>{sentence(claim.category)}</span>
      <span>{claim.status === 'cited' ? BASIS[claim.basis_label] : 'Contradicts a parsed fact'}</span>
      {claim.assertion_outcome === 'matches_fact' ? <StatusWord tone="ok">Matches a parsed fact</StatusWord> : null}
      {claim.scope_warning ? <StatusWord tone="warn">Says more than its source covers</StatusWord> : null}</p>
    <p className="row">{claim.citations.map(citation => {
      const found = numbered.get(`claim:${claim.ordinal}:${citation.evidence_id}`)!
      return <Cite key={found.id} number={found.number} target={{ locator: citation.locator ?? 'parsed fact', start: citation.start_line, end: citation.end_line }} open={open === found.id} onOpen={() => show(found.id)} />
    })}</p>
  </li>
  return <>
    {value.integrity_errors.length ? <div className="notice notice-fail" role="alert"><p className="notice-title">Some quotations failed verification.</p><CodeList codes={value.integrity_errors} /></div> : null}
    <ModelText source={<>{value.provider}, {value.returned_model ?? value.requested_model} · {when(value.created_at)}{entry.state === 'stale' ? <> · <StatusWord tone="warn">Out of date</StatusWord></> : null}</>}>
      <p className="muted">A cited statement quotes real code. That does not make the statement true.</p>
      {entry.stale_reasons.length ? <CodeList codes={entry.stale_reasons} /> : null}
      <div className="for-against">
        <section className="support"><h3>Cited</h3>{supported.length ? <ol className="claims">{supported.map(item)}</ol> : <p className="muted">No statement kept its citation.</p>}</section>
        <section className={against.length ? 'against' : undefined}><h3>Contradicted by parsed facts</h3>{against.length ? <ol className="claims">{against.map(item)}</ol> : <p className="muted">No contradiction was found. Only statements that name a checkable fact are compared.</p>}</section>
      </div>
      {value.unknowns.length ? <section><h3>What the model said it could not tell</h3><ul>{value.unknowns.map(text => <li key={text}>{visible(text)}</li>)}</ul></section> : null}
    </ModelText>
    <Disclosure label="How it was made"><dl className="record">
      <dt>Status</dt><dd>{sentence(value.status)}</dd>
      <dt>Context</dt><dd>{value.context_coverage ? sentence(value.context_coverage) : 'not recorded'}</dd>
      <dt>Origin</dt><dd>{entry.mode ? sentence(entry.mode) : 'not recorded'}{entry.reused_from_profile ? <> from profile <code>{entry.reused_from_profile.slice(0, 12)}</code></> : null}</dd>
      <dt>Profile</dt><dd><code>{value.generator_profile_digest.slice(0, 12)}</code></dd>
    </dl></Disclosure>
    {selected ? <CitationExhibit selected={selected} detail={detail} stale={entry.stale_reasons} onClose={close} /> : null}
  </>
}

function CitationExhibit({ selected: { claim, citation, number, id }, detail, stale, onClose }: { selected: Numbered; detail: EntityDetail; stale: string[]; onClose: () => void }) {
  const start = citation.start_line
  const count = citation.quote?.split(/\r\n|\r|\n/).length ?? 0
  const verified = citation.quote !== null
  const statement = <ModelText><p>{claim.text === null ? 'Withheld.' : visible(claim.text)}</p></ModelText>
  return <Exhibit id={id} title={`Exhibit ${number}`} tier={verified ? 'observed' : 'unknown'}
    basis={verified ? citation.kind === 'chunk' ? 'The quoted text is in the stored source. Whether it supports the statement is for you to judge.' : 'The statement cites a parsed fact.' : 'The quotation does not match the stored source.'}
    statement={statement} contradicts={claim.status === 'cited' ? undefined : <p>A parsed fact disagrees with this statement. The source below shows what was parsed.</p>}
    source={{ locator: citation.locator ?? detail.entity.locator, start, end: citation.end_line, text: citation.quote, textStart: start ?? 1, cited: start && count ? lineSet(start, start + count - 1) : undefined, missing: 'The quotation is withheld.' }}
    reasons={stale} gaps={[...(citation.verification && citation.verification !== 'verified' ? [citation.verification] : []), ...(claim.scope_warning ? ['The statement says more than its source covers.'] : []), ...detail.entity.limitations]} onClose={onClose} />
}

/** Plan first, which sends nothing. Then one approval sends exactly the listed content. */
function Generate({ entityKey }: { entityKey: string }) {
  const { projectId, snapshotId } = useProject()
  const client = useQueryClient()
  const [reviewing, setReviewing] = useState(false)
  const config = useQuery({ queryKey: ['semantic-generation'], queryFn: ({ signal }) => getGenerationConfig(signal) })
  const plan = useMutation({ mutationFn: () => createPlan(projectId, snapshotId, [entityKey]), onSuccess: () => setReviewing(true) })
  const run = useMutation({
    mutationFn: (value: GenerationPlan) => executePlan(projectId, snapshotId, value),
    onSuccess: () => setReviewing(false),
    onSettled: () => client.invalidateQueries({ queryKey: keys.analysis(projectId, snapshotId) }),
  })
  const item = plan.data?.items[0]
  if (config.error instanceof ApiError && config.error.disabled) {
    return <Panel title="New interpretation" level={3}><p className="muted">Turned off on this server. {config.error.message}</p></Panel>
  }
  return <Panel title="New interpretation" level={3}>
    <AsyncView query={config} loading="Reading the generation settings…">{value => <div className="stack">
      <p>{value.enabled ? <>Would be written by {value.provider}, <code>{value.model}</code>, {value.sharing_class === 'cloud' ? 'a cloud service' : 'on this machine'}.</> : 'Generation is turned off on this server, so nothing can be sent.'} <span className="muted">{value.retention_note}</span></p>
      {value.enabled ? <div className="row"><Button busy={plan.isPending} onClick={() => { run.reset(); plan.mutate() }}>Prepare a request</Button><span className="muted">Preparing sends nothing.</span></div> : null}
      {plan.error ? <ErrorNotice error={plan.error} title="The request could not be prepared." /> : null}
      {item?.disposition === 'ineligible' ? <div><p>This entity cannot be sent.</p>{item.reason ? <CodeList codes={[item.reason]} /> : null}</div> : null}
      {run.data ? <RunResult run={run.data} /> : null}
    </div>}</AsyncView>
    <ApprovalSheet request={reviewing && plan.data && item && item.disposition !== 'ineligible' ? approval(plan.data) : null}
      approveLabel={item?.disposition === 'reuse' ? 'Reuse this result' : 'Send this request'} busy={run.isPending} error={run.error}
      onApprove={() => run.mutate(plan.data!)} onClose={() => setReviewing(false)} />
  </Panel>
}

function approval(plan: GenerationPlan) {
  const item = plan.items[0]
  const reuse = item.disposition === 'reuse'
  return {
    title: reuse ? 'Reuse an earlier interpretation' : 'Send this source to a model', digest: plan.plan_digest,
    effect: reuse ? <p>An interpretation of identical input exists. It is attached to this snapshot, and nothing is sent.</p>
      : <p>One entity is sent to {plan.sharing_class === 'cloud' ? 'a cloud service' : 'an endpoint on this machine'}. {plan.retention_note}</p>,
    scope: [
      { label: 'Files that contribute', value: plan.contributing_locators.length ? <ul>{plan.contributing_locators.map(value => <li key={`${value.locator}:${value.role}`}><code>{visible(value.locator)}</code> {words(value.role)}, {plural(value.bytes, 'byte')}</li>)}</ul> : 'none' },
      { label: 'Request size', value: plural(item.request_bytes, 'byte') },
      { label: 'Limits', value: `${String(plan.caps.max_outbound_requests)} requests, ${String(plan.caps.deadline_seconds)} seconds` },
      ...(item.reuse_interpretation_id ? [{ label: 'Taken from', value: `${item.reuse_provider}, ${item.reuse_returned_model}` }] : []),
      { label: 'Valid until', value: when(plan.expires_at) },
    ],
    notProven: ['Statements that keep their citations quote real code. They can still be wrong.'],
  }
}

function RunResult({ run }: { run: GenerationRun }) {
  const rejected = run.attempts.flatMap(attempt => attempt.rejection_codes)
  return <div role="status"><p><StatusWord tone={run.state === 'complete' ? 'ok' : run.state === 'executing' ? 'none' : 'warn'}>{sentence(run.state)}</StatusWord> {plural(run.attempts_started, 'request')} sent{run.attempts.map(attempt => `, ${attempt.outcome ? words(attempt.outcome) : 'no answer yet'}`).join('')}.</p>
    <CodeList codes={[...rejected, ...run.diagnostics]} /></div>
}

function Earlier({ entityKey }: { entityKey: string }) {
  const { projectId, snapshotId } = useProject()
  const [open, setOpen] = useState(false)
  const history = useQuery({ queryKey: keys.analysis(projectId, snapshotId, 'interpretation-history', entityKey), enabled: open, queryFn: ({ signal }) => getEntryHistory(projectId, snapshotId, entityKey, signal) })
  return <details className="disclosure" onToggle={event => setOpen(event.currentTarget.open)}><summary>Interpretations in every snapshot</summary><div className="disclosure-body">
    {open ? <AsyncView query={history} loading="Loading earlier interpretations…" empty={{ when: value => !value.items.length, view: <p className="muted">None exist.</p> }}>{value =>
      <ul>{value.items.map(item => item.interpretation ? <li key={item.interpretation.interpretation_id}>{when(item.interpretation.created_at)}, {item.interpretation.provider}, {item.interpretation.returned_model ?? item.interpretation.requested_model}: {item.state === 'stale' ? 'out of date' : item.state}<CodeList codes={item.stale_reasons} /></li> : null)}</ul>}</AsyncView> : null}
  </div></details>
}
