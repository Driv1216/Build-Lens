import { Link } from 'react-router'
import type { OperatorSession, RunView } from '../../api/build'
import { pageHref } from '../../routes'
import { DataTable, Digest, Panel } from '../../ui'
import { Paths } from './Paths'
import { amount, unit } from './words'

/** What this Build may touch and spend, and the plan it came from. */
export function Scope({ session, view }: { session: OperatorSession; view: RunView }) {
  const { state, digest } = view
  const { grant } = state
  const limits = Object.entries(grant.budget.work).filter(([name]) => name !== 'repair_attempts_per_failure')
  const { vm } = grant.budget
  return <div className="stack">
    <Panel title="Files it may change">
      <dl className="record">
        <dt>Files</dt><dd><Paths items={grant.scope.paths} /></dd>
        <dt>Folders</dt><dd><Paths items={grant.scope.directories} folder /></dd>
        <dt>Edits allowed</dt><dd>{grant.scope.effects.join(', ') || 'None'}</dd>
        <dt>Never changed</dt><dd>{grant.scope.protected.length ? <Paths items={grant.scope.protected} /> : null}
          <span className="muted">CI workflows, Git hooks and similar files are protected by default.</span></dd>
        {grant.scope.unprotected?.length ? <><dt>Protection lifted</dt><dd><Paths items={grant.scope.unprotected} /></dd></> : null}
      </dl>
    </Panel>
    <Panel title="Budget">
      <DataTable caption={`${grant.budget.profile} profile`} rows={limits} rowKey={([name]) => name} empty="No limits recorded." columns={[
        { id: 'name', header: 'Resource', cell: ([name]) => unit(name) },
        { id: 'used', header: 'Used', numeric: true, cell: ([name]) => amount(name, state.used[name] ?? 0) },
        { id: 'limit', header: 'Limit', numeric: true, cell: ([name, limit]) => amount(name, limit) },
      ]} />
      <p className="muted">At most {grant.budget.work.repair_attempts_per_failure} repairs per failure. The sandbox has {vm.vcpus} CPUs, {vm.memory_mib.toLocaleString()} MiB of memory and {vm.writable_disk_mib.toLocaleString()} MiB of disk.</p>
    </Panel>
    <Panel title="Record">
      <dl className="record">
        <dt>Plan</dt><dd><Link to={pageHref(session.project, 'plan', { plan: grant.plan, revision: grant.revision })}>Open the approved revision</Link></dd>
        <dt>Strategy</dt><dd>{grant.strategy}</dd>
        <dt>Approval</dt><dd>{grant.approval ? `Strategy approval ${grant.approval_generation}` : 'Recorded before strategy approvals existed'}</dd>
        <dt>Build</dt><dd><Digest value={grant.run} label="Build ID" /></dd>
        <dt>Revision</dt><dd><Digest value={grant.revision_digest} label="revision digest" /></dd>
        <dt>Baseline</dt><dd><Digest value={grant.baseline} label="baseline digest" /></dd>
        <dt>Candidate</dt><dd><Digest value={state.checkpoint} label="candidate digest" /></dd>
        <dt>State</dt><dd><Digest value={digest} label="state digest" /></dd>
        <dt>Explanation</dt><dd><Link to={pageHref(session.project, 'explain', { kind: 'build', run: grant.run })}>Explain this Build</Link></dd>
      </dl>
    </Panel>
  </div>
}
