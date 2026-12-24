import { useMutation, useQueryClient } from '@tanstack/react-query'
import { ApiError } from '../../api/http'
import { declareRules, getRuleResults, type ConformanceResult } from '../../api/architecture'
import { keys } from '../../api/keys'
import { useProject } from '../../project/context'
import { useDraft } from '../../session/context'
import { Button, Digest, ErrorNotice, TextArea, Verdict, type Tone } from '../../ui'
import { CodeList, Disclosure } from '../evidence/Codes'
import { plural } from '../evidence/format'
import { ReadView } from '../evidence/ReadView'
import { visible } from '../evidence/visible'
import { EdgeRow } from './EdgeRows'
import { useItems } from './useItems'
import { useArch } from './useScope'
import { edgeItem } from './words'

const OUTCOMES: Record<ConformanceResult['outcome'], { tone: Tone; word: string; text: string }> = {
  not_satisfied: { tone: 'fail', word: 'Broken', text: 'These imports break the rule.' },
  satisfied_in_observed_graph: { tone: 'ok', word: 'Kept', text: 'No resolved import breaks the rule, and no unread file or import could.' },
  not_determinable: { tone: 'warn', word: 'Cannot be determined', text: 'No known import breaks the rule, but something it depends on was not read.' },
  selector_matches_nothing: { tone: 'warn', word: 'Checks nothing', text: 'A path in the rule matches no file, so the rule was not checked.' },
}
const EXAMPLE = '[\n  {"name": "domain is independent", "kind": "forbid",\n   "from": ["**/domain/**"], "to": ["**/application/**"]}\n]'

/** Rules the owner states, checked against the imports of this snapshot. Nothing is enforced. */
export function RulesView({ revision }: { revision: string }) {
  const { projectId, snapshotId } = useProject()
  const client = useQueryClient()
  const [draft, setDraft] = useDraft('architecture-rules')
  const results = useArch(revision, ['rules'], (project, snapshot, signal) => getRuleResults(project, snapshot, signal).catch((error: unknown) => {
    if (error instanceof ApiError && error.code === 'ARCHITECTURE_RULES_NOT_FOUND') return null
    throw error
  }))
  const { cite, exhibit } = useItems(results.data?.results.flatMap(item => item.witnesses.map(edgeItem)) ?? [], revision, results.data?.freshness_reasons ?? [])
  const current = results.data ? JSON.stringify(results.data.results.map(item => item.rule), null, 2) : ''
  const save = useMutation({
    mutationFn: (text: string) => {
      let rules: unknown
      try { rules = JSON.parse(text) } catch { throw new Error('This is not valid JSON.') }
      if (!Array.isArray(rules)) throw new Error('Write a list of rules, in square brackets.')
      return declareRules(projectId, rules)
    },
    onSuccess: () => { setDraft(''); return client.invalidateQueries({ queryKey: keys.analysis(projectId, snapshotId, 'architecture') }) },
  })
  return <div className="stack">
    <p className="muted">Rules state what you intend. They are checked against this snapshot and never enforced.</p>
    <ReadView query={results} loading="Checking the rules…" errorTitle="The rules could not be checked.">{value => value === null ? <p>No rule is stated for this project.</p> : <>
      {value.results.map(item => <section key={String(item.rule.name)} className="stack-tight arch-cycle"><h3>{visible(String(item.rule.name))}</h3>
        <Verdict tone={OUTCOMES[item.outcome].tone} status={OUTCOMES[item.outcome].word} reason={OUTCOMES[item.outcome].text} gaps={item.coverage_qualifier.length}><CodeList codes={item.coverage_qualifier} /></Verdict>
        {item.outcome === 'selector_matches_nothing' ? <ul>{Object.entries(item.matched).filter(([, count]) => !count).map(([selector]) => <li key={selector}><code>{visible(selector)}</code></li>)}</ul> : null}
        {item.witnesses.length ? <ol className="statements">{item.witnesses.map(edge => <EdgeRow key={edge.key} edge={edge} cite={cite} side="both" />)}</ol> : null}
        {item.witness_total > item.witnesses.length ? <p className="muted">{plural(item.witness_total - item.witnesses.length, 'more import')} not listed.</p> : null}</section>)}
      <div className="muted">Version {value.rule_set_version} <Digest value={value.rule_set_digest} label="rule set digest" /></div></>}</ReadView>
    <Disclosure label={results.data ? 'Replace the rules' : 'State rules'} open={results.data === null || draft !== ''}><form className="stack" onSubmit={event => { event.preventDefault(); save.mutate(draft) }}>
      <TextArea label="Rules" evidence rows={8} value={draft} placeholder={current || EXAMPLE} onChange={event => setDraft(event.target.value)}
        hint={<>A list of rules in JSON. <code>forbid</code> takes <code>from</code> and <code>to</code>, <code>layers</code> takes a list from top to bottom. Paths may use *, ** and ?. This saves a new version of all rules.</>} />
      <div className="row"><Button type="submit" busy={save.isPending} disabled={!draft.trim()}>Save as a new version</Button>{draft ? null : <Button variant="quiet" onClick={() => setDraft(current || EXAMPLE)}>{current ? 'Start from the current rules' : 'Start from the example'}</Button>}</div>
      {save.error ? <ErrorNotice error={save.error} title="The rules were not saved." /> : null}</form></Disclosure>
    {exhibit}
  </div>
}
