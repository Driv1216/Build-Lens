import { Route, Routes } from 'react-router'
import { ProjectProvider } from '../../project/ProjectProvider'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, test, vi } from 'vitest'
import { buildRun, plan, PLAN, PROJECT, RUN, session } from '../../test/data'
import { address, Providers, renderApp } from '../../test/render'
import { paired, reply, StubServer } from '../../test/server'
import { PrepareBuild } from './PrepareBuild'
import { outboundRequest } from './requests'
import { Report } from './Report'
import { runKey } from './useRun'

const builds = '/p/' + PROJECT + '/build'
const url = builds + '?run=' + RUN
const grant = buildRun.grant
const retained = {
  revision: { ...plan, id: grant.revision, contract: 'plan.v2', completeness: 'complete', analytical_validity: 'valid',
    draft: { ...plan.draft, strategies: [{ id: grant.strategy, title: 'Deduplicate', rationale: '', tasks: [], decisions: [], risks: [], tradeoffs: [],
      changes: [{ id: 'c', target: grant.scope.paths[0], description: 'Check first', evidence: [] }] }] } },
  digest: grant.revision_digest, approval: 'approved', freshness: 'current', integrity: 'verified', evidence_verification: 'verified', changed_authority: [],
}

test('an approved plan previews the scope and creates only the reviewed grant', async () => {
  const server = new StubServer({ ...paired,
    'POST /projects/:project/plans/:plan/revisions/:revision/review': { current: 'approved', binding_current: true },
    'POST /projects/:project/builds/preview': reply(200, grant, { ETag: '"' + 'a'.repeat(64) + '"' }),
    'POST /projects/:project/builds': buildRun,
  })
  vi.stubGlobal('fetch', server.fetch)
  const change = vi.fn()
  render(<Providers path={'/p/' + PROJECT + '/plan'}><Routes><Route path="/p/:project/*" element={<ProjectProvider projectId={PROJECT}><PrepareBuild project={PROJECT} plan={PLAN} retained={retained} onRequestChanges={change} /></ProjectProvider>} /></Routes></Providers>)
  await userEvent.click(await screen.findByText('Prepare a Build'))
  await userEvent.type(await screen.findByLabelText('Requested changes'), 'Narrow scope{Enter}')
  expect(server.called('POST', /builds$/)).toHaveLength(0)
  expect(server.called('POST', /preview$/)[0].body).toMatchObject({ revision_digest: retained.digest, strategy: grant.strategy, scope: { paths: grant.scope.paths } })
  await userEvent.click(screen.getByText('Request changes'))
  expect(change).toHaveBeenCalledWith('Narrow scope')
  await userEvent.click(screen.getByText('Prepare a Build'))
  await userEvent.click(await screen.findByText('Create the Build'))
  expect(server.called('POST', /builds$/)[0].body).toEqual(grant)
})

test('Build list and changed grant require a fresh review before an exact approval', async () => {
  const { server, client } = renderApp(builds, { ...paired, 'POST /projects/:project/builds/:run/approve': {} })
  await userEvent.click(await screen.findByRole('link', { name: /2026/ }))
  expect(address()).toBe(url)
  await userEvent.click(await screen.findByText('Review the grant'))
  const approve = screen.getByText('Approve this grant')
  const digest = 'e'.repeat(64)
  const state = runKey(PROJECT, RUN, 'state')
  server.set({ 'GET /projects/:project/builds/:run': reply(200, buildRun, { 'X-Build-Grant-Digest': digest }) })
  await client.invalidateQueries({ queryKey: state })
  await waitFor(() => expect(approve).toBeDisabled())
  await userEvent.click(screen.getByText('I have reviewed the new scope'))
  await userEvent.click(approve)
  expect(server.called('POST', /approve$/)).toMatchObject([{ headers: { 'x-build-csrf': session.csrf }, body: { confirmation: digest, generation: 2 } }])
  expect(server.unknown).toEqual([])
})

test('model request identifies the bound route only when present', () => {
  const pending = { request_digest: 'x', provider: 'local', model: 'coder', expires: 1, token_reservation: 10, body: {}, settings: {} }
  const route = { key: 'local/coder', reason: 'OPERATOR_PINNED_UNQUALIFIED', qualification: 'unqualified', locality: 'loopback_attested' }
  expect(outboundRequest(pending).scope.some(item => item.label === 'Route')).toBe(false)
  expect(outboundRequest({ ...pending, route }).scope).toContainEqual({ label: 'Route', value: expect.stringMatching(/operator choice.*unqualified.*loopback attested/) })
})

test('a deep link restores verification, limited evidence and an interrupted application', async () => {
  renderApp(url + '&tab=verification&verification=v&application=a', { ...paired,
    'GET /projects/:project/builds/:run/verification/v': { state: { id: 'v', status: 'complete', scope: { checkpoint: buildRun.checkpoint }, receipts: [], checks: [], obligations: [],
      report: { version: 'build-verification.v2', status: 'partially_verified', requirements: [{ requirement: 'r', origin: 'preserved_only' }],
        regression: { status: 'regression_not_executed', reason: 'no_policy', executed: [], not_executed: [] } } } },
    'GET /projects/:project/builds/:run/application/a': { state: { status: 'recovery_required', steps: [], proposal: { rows: [] } } },
    'POST /projects/:project/builds/:run/application/a/recovery/preview': { proposal: { action: 'restore', rows: [], skipped: [{ path: 'keep.py', reason: 'CONTENT_CHANGED_BY_SOMEONE_ELSE' }] } },
  })
  expect(await screen.findByText('Already passed before the change')).toBeInTheDocument()
  expect(screen.getByText(/Not executed: none/)).toBeInTheDocument()
  expect(screen.getByText('Partially verified')).toBeInTheDocument()
  await userEvent.click(screen.getByRole('tab', { name: 'Application' }))
  await userEvent.click(await screen.findByText('Preview undoing it'))
  expect(await screen.findByText('keep.py')).toBeInTheDocument()
  expect(address()).toContain('verification=v&application=a')
})

test('legacy reports do not imply repository checks ran', () => {
  render(<Report report={{ status: 'unverified' }} obligations={[]} />)
  expect(screen.getByText(/Not recorded by this version/)).toBeInTheDocument()
})

test('a blocked application needs explanations and explicit partial acceptance', async () => {
  const evidence = { status: 'partially_verified', contradictions: [{ receipt: 'r1', obligation: 'o1' }] }
  const { server } = renderApp(url + '&tab=application', { ...paired,
    'GET /projects/:project/builds/:run': { ...buildRun, status: 'ready_for_verification' },
    'GET /projects/:project/builds/:run/verifications': { items: [{ id: 'v', checkpoint: buildRun.checkpoint, status: 'complete', report_status: evidence.status }] },
    'POST /projects/:project/builds/:run/application/preview/v': { confirmation: null, blockers: [{ code: 'CONTRADICTION' }], proposal: { rows: [], evidence } },
  })
  await userEvent.click(await screen.findByText('Preview the change'))
  expect(await screen.findByText('This cannot be approved yet.')).toBeInTheDocument()
  expect(screen.queryByText('Review and apply')).toBeNull()
  await userEvent.click(screen.getByLabelText(/I accept/))
  expect(screen.getByText('Update the preview')).toBeDisabled()
  const reason = 'Earlier receipt covers a different setup.'
  fireEvent.change(screen.getByRole('textbox', { name: /Why receipt/ }), { target: { value: reason } })
  await userEvent.click(screen.getByText('Update the preview'))
  expect(server.called('POST', /preview\/v$/)[1].body).toEqual({ explanations: { r1: reason }, accept_partially_verified: true })
})
