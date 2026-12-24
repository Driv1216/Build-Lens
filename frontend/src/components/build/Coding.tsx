import type { BuildRun, OperatorSession, RunView } from '../../api/build'
import { Button, Digest, MarginRow, Panel, StatusWord } from '../../ui'
import { phrase } from '../operator/paired'
import { Raw, WriteError } from '../operator/parts'
import { RuntimeScenario } from './RuntimeScenario'
import { useRunStep, type RunStep } from './useRun'

const PHASES: Record<string, string> = {
  idle: 'No request is prepared.', preparing: 'A request was being prepared.', awaiting_outbound: 'One request is waiting for your approval.',
  model_running: 'A request was sent and its answer is not recorded.', action_ready: 'The model proposed an action. It has not run.',
  action_running: 'A proposed action started and has not settled.', paused: 'The agent is paused.',
}
const ACTIONS: Record<string, string> = {
  edit_candidate: 'Edit files in the private copy', read_candidate: 'Read files of the candidate', read_ranges: 'Read parts of the candidate',
  search_candidate: 'Search the candidate', analyze_candidate: 'Analyse files of the candidate', query_baseline: 'Look something up in the snapshot',
  task_implemented: 'Mark a task as implemented', task_no_change: 'State that a task needs no edit', run_diagnostic: 'Run a diagnostic in the sandbox', stop: 'Stop',
}

/** The coding rounds and the plan's tasks. Everything here is a model's proposal until a check says otherwise. */
export function Coding({ session, view }: { session: OperatorSession; view: RunView }) {
  const { state } = view
  const step = useRunStep(session, view)
  return <div className="stack">
    <WriteError error={step.error} title="The step was refused. The Build is unchanged." />
    <Tasks state={state} step={step} />
    <Agent state={state} step={step} />
    <RuntimeScenario session={session} view={view} />
  </div>
}

function Tasks({ state, step }: { state: BuildRun; step: RunStep }) {
  return <Panel title="Tasks"><ul className="plain-list">{state.tasks.map(task => <MarginRow as="li" key={task.id}
    margin={<StatusWord tone="none">{phrase(task.status)}</StatusWord>}>
    <strong>{task.id}</strong>
    {task.prerequisites.length ? <p className="muted">After {task.prerequisites.join(', ')}</p> : null}
    {task.no_change ? <><p>Claimed to need no edit: {task.no_change.rationale}</p><p className="muted">Verification must still show it.</p></> : null}
    {task.status === 'implementing' && state.status === 'ready' ? <Button busy={step.isPending}
      onClick={() => step.mutate({ path: 'complete-task', details: { task: task.id } })}>Mark {task.id} as implemented</Button> : null}
  </MarginRow>)}</ul></Panel>
}

function Agent({ state, step }: { state: BuildRun; step: RunStep }) {
  const { agent } = state
  if (!agent) return <Panel title="Coding agent"><p className="muted">The agent has not started.</p></Panel>
  const { decision } = agent
  const kind = decision?.action.kind ?? ''
  return <Panel title="Coding agent">
    <div className="stack">
      <p>{PHASES[agent.phase] ?? phrase(agent.phase)}{agent.stop_reason ? ` It stopped for this reason: ${phrase(agent.stop_reason).toLowerCase()}.` : ''} <span className="muted">Rounds so far: {agent.steps}.</span></p>
      {decision ? <section className="model-text" aria-label="Proposed action">
        <p className="muted">Model interpretation</p>
        <p>{decision.rationale}</p>
        <p><strong>{ACTIONS[kind] ?? phrase(kind || 'unnamed action')}</strong></p>
        <Raw label="Exact action" value={decision.action} />
      </section> : null}
      {decision && agent.phase === 'action_ready' ? <Button variant="primary" className="align-start" busy={step.isPending} onClick={() => step.mutate({ path: 'agent/advance' })}>Run this action</Button> : null}
      {agent.observations.length ? <details><summary>Latest observations</summary>
        <ul className="plain-list">{agent.observations.slice(-6).reverse().map((item, index) => <MarginRow as="li" key={index} margin={phrase(item.kind)}>
          {item.outcome ? <p>{item.outcome}</p> : null}
          <p className="row"><span className="muted">Candidate</span> <Digest value={item.checkpoint} label="candidate digest" /></p>
          <Raw label="Record" value={item.payload} />
        </MarginRow>)}</ul></details> : null}
    </div>
  </Panel>
}
