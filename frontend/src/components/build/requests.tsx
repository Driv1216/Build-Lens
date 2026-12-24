import type { BuildGrant, PendingRequest } from '../../api/build'
import type { ApprovalRequest } from '../../ui'
import { plural } from '../operator/paired'
import { Raw } from '../operator/parts'
import { routeScope } from '../operator/route'
import { Paths } from './Paths'
import { amount } from './words'

function budgetText({ work, vm }: BuildGrant['budget']) {
  return `${amount('', work.model_admissions ?? 0)} model requests, ${amount('', work.model_tokens ?? 0)} tokens, ${plural(work.edit_batches ?? 0, 'edit batch', 'edit batches')}, ${plural(work.verification_jobs ?? 0, 'verification check')}, ${plural(Math.round((work.active_seconds ?? 0) / 60), 'active minute')}; ${vm.vcpus} CPUs and ${vm.memory_mib.toLocaleString()} MiB in the sandbox`
}

/** What a write grant allows. Used when the Build is prepared and again when it is approved. */
export function grantScope(grant: BuildGrant): ApprovalRequest['scope'] {
  return [
    { label: 'Files', value: <Paths items={grant.scope.paths} /> },
    { label: 'Folders', value: <Paths items={grant.scope.directories} folder /> },
    { label: 'Edits allowed', value: grant.scope.effects.join(', ') || 'None' },
    { label: 'Never changed', value: <>{grant.scope.protected.length ? <Paths items={grant.scope.protected} /> : null}<span className="muted">Files that run outside review, such as CI workflows and Git hooks, are protected by default.</span></> },
    ...(grant.scope.unprotected?.length ? [{ label: 'Protection lifted', value: <Paths items={grant.scope.unprotected} /> }] : []),
    { label: 'Strategy', value: grant.strategy },
    { label: 'Budget', value: `${grant.budget.profile}: ${budgetText(grant.budget)}` },
  ]
}

export function grantRequest(grant: BuildGrant, digest: string): ApprovalRequest {
  return {
    title: 'Approve this write grant', digest, scope: grantScope(grant),
    effect: <p>Lets this Build edit the files below in a private copy, within the budget. Your checkout does not change.</p>,
    notProven: ['That the change will be correct. Verification is separate and needs its own approval.', 'That these are all the files the change needs. An edit outside them is refused.'],
  }
}

export function outboundRequest(pending: PendingRequest): ApprovalRequest {
  const content = { body: pending.body, settings: pending.settings }
  const expired = pending.expires * 1000 < Date.now()
  return {
    title: 'Send this model request', digest: pending.request_digest,
    effect: <><p>Sends exactly the content below to {pending.provider}, once. The answer can propose one action, which you see before it runs.</p>
      {expired ? <p className="notice notice-warn">This request has expired and will be refused. Prepare another one.</p> : null}
      <Raw label="Content to be sent" value={content} /></>,
    scope: [
      { label: 'Destination', value: `${pending.provider}, ${pending.model}` },
      ...routeScope(pending.route),
      { label: 'Size', value: `${amount('_bytes', new Blob([JSON.stringify(pending.body)]).size)}; ${pending.token_reservation.toLocaleString()} tokens reserved from the budget` },
      { label: 'Expires', value: new Date(pending.expires * 1000).toLocaleString() },
    ],
    notProven: ['That the answer will be right or useful.', 'What the provider keeps after it receives this content.'],
  }
}

