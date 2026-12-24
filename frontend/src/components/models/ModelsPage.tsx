import { useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { keys } from '../../api/keys'
import { catalog, decisions, explain, policy, type Policy, type Preview, type Rule } from '../../api/routing'
import { useProject } from '../../project/context'
import { Page } from '../../shell/Page'
import { AsyncView, Button, DataTable, ErrorNotice, Panel, SelectField, StatusWord, TextField } from '../../ui'
import { phrase, when } from '../operator/paired'
import { Raw } from '../operator/parts'

const reasons: Record<string, string> = {
  DISABLED: 'Model disabled', NOT_ALLOWED: 'Outside the allowed list', NOT_PINNED: 'Another model is pinned',
  ADAPTER_UNSUPPORTED: 'Unsupported adapter', NOT_CONFIGURED: 'Provider or model not configured',
  CAPABILITY_MISSING: 'Missing a required capability', CONTEXT_TOO_SMALL: 'Context window too small',
  OUTPUT_LIMIT: 'Output bound too large', DISCLOSURE_LOCAL_ONLY: 'Content must stay local',
  DISCLOSURE_UNKNOWN: 'Disclosure permission unknown', LOCALITY_NOT_ATTESTED: 'No local attestation',
  PRICE_UNKNOWN: 'Price unknown', OVER_BUDGET: 'Above the cost limit', NOT_QUALIFIED: 'No qualifying comparison',
  OPERATOR_PINNED: 'Operator choice', OPERATOR_PINNED_UNQUALIFIED: 'Operator choice, unqualified',
  CHEAPEST_QUALIFIED: 'Cheapest qualified model', PINNED_MODEL_INELIGIBLE: 'Pinned model ineligible',
  TASK_NOT_ROUTED: 'Routing is unavailable for this task', NO_QUALIFIED_ROUTE: 'No qualified route',
  POLICY_MISSING: 'No applicable policy', POLICY_CATALOG_CHANGED: 'The catalog changed. Review the policy again.',
}
const reason = (code: string) => reasons[code] ?? phrase(code)
const money = (value: string | null) => value == null ? 'Unknown' : '$' + value
const key = (project: string, ...parts: unknown[]) => [...keys.project(project), 'routing', ...parts]

export default function ModelsPage() {
  const { projectId } = useProject()
  const models = useQuery({ queryKey: key(projectId, 'catalog'), queryFn: ({ signal }) => catalog(signal) })
  const policies = useQuery({ queryKey: key(projectId, 'policy'), queryFn: ({ signal }) => policy(projectId, signal) })
  return <Page title="Models" description="Inspect the installed catalog, check how this project would route a request and see what providers reported.">
    <AsyncView query={models} loading="Reading the catalog…">{data => <>
      <div className="notice">
        <p className="notice-title">{data.routing_enabled ? 'Routing is on.' : 'Routing is off.'}</p>
        <p><code>BUILDLENS_MODEL_ROUTING_ENABLED={String(data.routing_enabled)}</code>. {data.routing_enabled ? 'These rules apply only to supported tasks.' : 'The server uses its existing model settings. You can still preview the rules.'}</p>
      </div>
      <Panel title="Model catalog">
        <DataTable caption={'Revision ' + data.revision} rows={data.models} rowKey={item => item.key} empty="No models registered. Import a catalog in the terminal." columns={[
          { id: 'model', header: 'Model', cell: item => <><code>{item.key}</code><p>{item.provider} · {item.model} · {item.enabled ? 'Enabled' : 'Disabled'}</p></> },
          { id: 'where', header: 'Location', cell: item => item.locality_label },
          { id: 'context', header: 'Context / output tokens', cell: item => item.context_tokens.toLocaleString() + ' / ' + item.max_output_tokens.toLocaleString() },
          { id: 'features', header: 'Capabilities', cell: item => item.capabilities.map(phrase).join(', ') || 'None listed' },
          { id: 'price', header: 'Price today', cell: item => item.priced_today ? <Raw label="Recorded prices" value={item} /> : 'Unknown' },
        ]} />
        <p className="muted">{data.note} Locality is operator-attested. A loopback server can forward requests.</p>
        {data.ask ? <Rules title="Ask · installation rule" rules={[data.ask]} /> : null}
      </Panel>
    </>}</AsyncView>
    <Panel title="Project policy">
      <AsyncView query={policies} loading="Reading routing rules…">{data => <>
        <p>{data.note}</p>
        {data.active ? <PolicyRules policy={data.active} title="Project rules" /> : <p>No project policy recorded.</p>}
        {data.shadow ? <PolicyRules policy={data.shadow} title="Shadow rules · comparison only" /> : null}
      </>}</AsyncView>
    </Panel>
    {models.data?.models.length ? <TryRoute project={projectId} tasks={models.data.routed_tasks} /> : null}
    <Recorded project={projectId} />
  </Page>
}

function PolicyRules({ policy, title }: { policy: Policy; title: string }) {
  return <>
    {policy.catalog_changed ? <p className="notice notice-warn">Inactive. The catalog changed. Review this policy in the terminal.</p> : null}
    <Rules title={title + ' · revision ' + policy.revision} rules={policy.rules} inactive={policy.inactive_tasks} />
  </>
}
function Rules({ title, rules, inactive = [] }: { title: string; rules: Rule[]; inactive?: string[] }) {
  return <DataTable caption={title} rows={rules} rowKey={rule => rule.task} empty="No rules." columns={[
    { id: 'task', header: 'Task', cell: rule => phrase(rule.task) + (inactive.includes(rule.task) ? ' · inactive' : '') },
    { id: 'allowed', header: 'Allowed', cell: rule => rule.allowed.join(', ') || 'None' },
    { id: 'choice', header: 'Selection', cell: rule => rule.pinned ? rule.pinned + (rule.allow_unqualified ? ' · allows unqualified' : ' · requires qualification') : 'Cheapest qualified' },
    { id: 'limit', header: 'Per request', cell: rule => (rule.max_usd == null ? 'No cost limit' : money(rule.max_usd)) + (rule.require_local ? ' · local only' : '') },
  ]} />
}

function TryRoute({ project, tasks }: { project: string; tasks: string[] }) {
  const preview = useMutation({ mutationFn: (request: Preview) => explain(project, request) })
  const result = preview.data
  return <Panel title="Preview a route">
    <form className="form" onChange={() => preview.reset()} onSubmit={event => {
      event.preventDefault()
      const data = new FormData(event.currentTarget)
      preview.mutate({ task: String(data.get('task')), disclosure: String(data.get('disclosure')), needs: data.getAll('needs').map(String),
        input_tokens_upper: Number(data.get('input')), max_output_tokens: Number(data.get('output')) })
    }}>
      <p>Tests the selected limits against the rules. Nothing is sent to a provider or retained.</p>
      <div className="form-row">
        <SelectField label="Task" name="task">{tasks.map(task => <option key={task} value={task}>{phrase(task)}</option>)}</SelectField>
        <SelectField label="Disclosure" name="disclosure"><option value="approval_required">Approval required</option><option value="local_only">Local only</option><option value="unknown">Unknown</option></SelectField>
      </div>
      <div className="form-row">
        <TextField label="Input token bound" name="input" type="number" min={0} max={100000000} required />
        <TextField label="Output token limit" name="output" type="number" min={1} max={10000000} required />
      </div>
      <fieldset><legend>Required capabilities</legend><div className="row">{['json_schema', 'image_input', 'token_count'].map(item =>
        <label key={item} className="check"><input type="checkbox" name="needs" value={item} defaultChecked={item === 'json_schema'} />{phrase(item)}</label>)}</div></fieldset>
      <Button type="submit" variant="primary" busy={preview.isPending}>Preview route</Button>
    </form>
    {preview.error ? <ErrorNotice error={preview.error} /> : null}
    {result ? <div className="stack" aria-live="polite">
      <p><strong>{result.selected ?? 'No selection'}</strong> · {reason(result.reason)}</p>
      <p>{result.note}</p>
      <DataTable caption="All candidates" rows={result.candidates} rowKey={item => item.key} empty="No candidates considered." columns={[
        { id: 'key', header: 'Model', cell: item => <code>{item.key}</code> },
        { id: 'choice', header: 'Decision', cell: item => <StatusWord tone={item.eligible ? 'none' : 'warn'}>{item.key === result.selected ? 'Selected' : item.eligible ? 'Eligible' : 'Rejected'}</StatusWord> },
        { id: 'reasons', header: 'Reasons', cell: item => item.reasons.map(reason).join(' · ') || 'No exclusions' },
        { id: 'evidence', header: 'Evidence', cell: item => phrase(item.qualification) + ' · ' + phrase(item.locality) },
        { id: 'cost', header: 'Ceiling', cell: item => money(item.ceiling_usd) },
      ]} />
    </div> : null}
  </Panel>
}

function Recorded({ project }: { project: string }) {
  const [offset, setOffset] = useState(0)
  const query = useQuery({ queryKey: key(project, 'usage', offset), queryFn: ({ signal }) => decisions(project, offset, signal) })
  return <Panel title="Recorded usage">
    <p className="muted">A decision alone does not show that a request was sent. Ask spending is excluded.</p>
    <AsyncView query={query} loading="Reading recorded decisions…">{page => <>
      <DataTable caption="Routing decisions, newest first" rows={page.items} rowKey={item => item.id} empty="No decisions on this page." columns={[
        { id: 'task', header: 'Task', cell: item => <>{phrase(item.task)}{item.shadow_of ? ' · shadow' : ''}<p>{when(item.created_at)}</p></> },
        { id: 'route', header: 'Route', cell: item => <>{item.selected ?? 'No selection'}<p>{reason(item.reason)}</p>{item.qualification}</> },
        { id: 'cost', header: 'Ceiling', cell: item => money(item.ceiling_usd) },
        { id: 'usage', header: 'Reported use', cell: item => item.usage.length ? <>{item.usage.map((usage, i) => <p key={i}>{phrase(usage.outcome)} · Input {usage.input_tokens ?? 'not measured'} · Output {usage.output_tokens ?? 'not measured'} · Cost {money(usage.actual_usd)}</p>)}<Raw label="Usage details" value={item.usage} /></> : 'No usage recorded' },
      ]} />
      <div className="row">
        {offset ? <Button onClick={() => setOffset(offset - page.limit)}>Previous decisions</Button> : null}
        {page.items.length === page.limit ? <Button onClick={() => setOffset(offset + page.limit)}>Older decisions</Button> : null}
      </div>
    </>}</AsyncView>
  </Panel>
}
