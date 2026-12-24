import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, test } from 'vitest'
import { PROJECT } from '../../test/data'
import { paired, refuse, type StubRequest } from '../../test/server'
import { renderApp } from '../../test/render'

const root = '/p/' + PROJECT + '/'
const empty = { items: [], cursor: null }
test('discovery refreshes both catalog and connection revision before another write', async () => {
  let revision = 1
  const connection = { id: 'c', provider: 'github', tenant: 'orders', status: 'active', grant_generation: 1 }
  const { server } = renderApp(root + 'integrations', { ...paired,
    'GET /projects/:project/integrations/status': { connections_enabled: true, permits: { minted: 0, redeemed: 0, refused: 0 } },
    'GET /projects/:project/connections': () => ({ items: [{ ...connection, revision }], cursor: null }),
    'GET /projects/:project/connections/c/catalog': () => ({ entries: revision > 1 ? [{ id: 'x', name: 'Read orders', quarantine_reasons: [], blockers: [], review_status: 'quarantined' }] : [] }),
    'POST /projects/:project/connections/c/discover': () => { revision++; return {} },
    'GET /projects/:project/integrations/profiles': [],
    'GET /projects/:project/ci-profiles': empty, 'GET /projects/:project/external/attempts': empty,
  })
  await userEvent.click(await screen.findByText('Catalog'))
  await screen.findByText(/No catalog entries/)
  await userEvent.click(screen.getByText('Discover'))
  await screen.findByText('Read orders')
  await userEvent.click(screen.getByText('Discover'))
  await waitFor(() => expect(server.called('POST', /discover$/)[1].body).toMatchObject({ expected_revision: 2 }))
})

test('traces distinguish loading, failure and successful empty responses', async () => {
  const route = 'GET /projects/:project/observability/records/traces'
  let resolve!: (value: unknown) => void
  const pending = new Promise(done => { resolve = done })
  const { server } = renderApp(root + 'runs', { ...paired, [route]: () => pending })
  await screen.findByText('Refresh')
  expect(screen.queryByText('No records on this page.')).toBeNull()
  resolve(refuse(500, 'READ_FAILED'))
  await screen.findByText('READ_FAILED')
  server.set({ [route]: { rows: [], more: false } })
  await userEvent.click(screen.getByText('Refresh'))
  await screen.findByText('No records on this page.')
  expect(screen.queryByText('READ_FAILED')).toBeNull()
})

test.each(['claims', 'memory', 'artifacts', 'visual', 'runs', 'skills', 'reviews', 'integrations'])('%s offers no pairing when disabled', async page => {
  renderApp(root + page, { 'GET /build-sessions/current': refuse(503, 'BUILD_DISABLED') })
  await screen.findByText('Turned off on this server')
  expect(screen.queryByLabelText('Pairing code')).toBeNull()
})

test('media vision preview shows model route when present and maps specific provider failures', async () => {
  const art = { id: 'a1', state: 'available', purpose: 'design', created: '2026-12-01T10:00:00Z' }
  const route = { key: 'local/vision', reason: 'OPERATOR_PINNED_UNQUALIFIED', qualification: 'unqualified', locality: 'loopback_attested', ceiling_usd: null }
  const { server } = renderApp(root + 'artifacts', { ...paired,
    'GET /projects/:project/media': [art],
    'GET /projects/:project/media/references': [],
    'GET /projects/:project/media/artifacts/a1': { total: 1, page: { width: 100, height: 100, ocr: 'done' }, regions: [], trace: [] },
    'POST /projects/:project/media/ask': ({ body }: StubRequest) => {
      const ask = (body as { ask: { approval: string | null } }).ask
      if (!ask.approval) {
        return { review: 'd'.repeat(64), plan: { route, provider: 'local', model: 'vision', request: 'r1', local_upper_estimate: 100 },
          disclosure: { classification: 'local_only', dependencies: ['a1'] }, evidence: { items: [{ page: 1, order: 1, text: 'Header', kind: 'text', box: [0,0,10,10], links: [] }], missing: [] } }
      }
      return refuse(429, 'MEDIA_PROVIDER_RATE_LIMITED')
    },
  })
  await userEvent.type(await screen.findByLabelText('Engineering question'), 'What is in the header?')
  await userEvent.click(screen.getByRole('button', { name: 'Preview vision request' }))
  await userEvent.click(await screen.findByRole('button', { name: 'Review request' }))
  expect(await screen.findByText(/local\/vision.*operator choice.*unqualified.*loopback attested/)).toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: 'Approve' }))
  expect(await screen.findByText(/provider rate limit was reached/i)).toBeInTheDocument()
  expect(server.called('POST', /media\/ask$/).length).toBe(2)
})

test('media reference revocation uses a dialog and updates the list', async () => {
  let revoked: string | null = null
  const { server } = renderApp(root + 'artifacts', { ...paired,
    'GET /projects/:project/media': [],
    'GET /projects/:project/media/references': () => [{ id: 'ref1', revision: 'rev12345678', page: 1, revoked }],
    'POST /projects/:project/media/references/ref1/revoke': () => { revoked = '2026-12-01T11:00:00Z'; return {} },
  })
  await userEvent.click(await screen.findByRole('button', { name: 'Revoke' }))
  await screen.findByText('Revoke this reference?')
  await userEvent.click(screen.getByRole('button', { name: 'Revoke reference' }))
  await screen.findByText('Revoked')
  expect(server.called('POST', /references\/ref1\/revoke$/)).toHaveLength(1)
})

test('reviews page shows advisory mode, would_block findings, limits, unassessed paths, and refusal code', async () => {
  const pub = {
    id: 'p1', review: 'r1', repository: 'acme/app', pull_number: 42, commit: 'a'.repeat(40),
    event: 'REQUEST_CHANGES', findings: ['f1'], body_digest: 'b'.repeat(64), external_attempt: null,
    state: 'previewed', observed_head: null, code: null, digest: 'd'.repeat(64), revision: 1,
    current_head_clearance: 'withheld', body: 'Legacy preview',
  }
  const review = {
    id: 'r1', origin: 'github_pr', series: 'pr:42', state: 'completed', matcher_mode: 'exact',
    created_at: '2026-12-01T10:00:00Z', revision: 1, model_pass: 'none', gaps: [], extra_future_field: true,
    coverage: { manifest: 'complete', listed_paths: 2, observed_total: 2, unknown_paths: false, unassessed_paths: 1, eligible: 2, analyzed: 2, semantic_ratio: 1, impact: 'complete', impact_frontier: 0, execution: 'none', continuation: null, caps_reached: [] },
    recommendation: { outcome: 'no_blocking_findings', clearance: 'cleared', policy: null, policy_revision: null, matched_rules: [], withheld: [], system_restrictions: [], decisions: [], enforcement: 'advisory', would_block: ['f1'], limits: ['STATIC_RULES_ONLY', 'PRECISION_NOT_MEASURED'] },
    counts: {}, comparison: { manifest: 'complete', metadata_only: false, introduction_claims: true, gaps: [], digest: 'c'.repeat(64) },
    impact: { coverage: 'complete', frontier: [], affected_tests: [], caps_reached: [] }, evaluated: {}, publications: [pub],
  }
  renderApp(root + 'reviews', { ...paired,
    'GET /projects/:project/reviews': { items: [review], cursor: null },
    'GET /projects/:project/reviews/r1': review,
    'GET /projects/:project/reviews/r1/paths': { items: [], after: null },
    'GET /projects/:project/reviews/r1/matches': { items: [], after: null, note: 'Exact only.' },
    'GET /projects/:project/reviews/r1/declarations': { items: [], after: null },
    'GET /projects/:project/reviews/r1/findings': { items: [], recommendation: review.recommendation },
    'POST /projects/:project/reviews/publications/p1/approve': refuse(403, 'REVIEW_ADVISORY_MODE_NEVER_BLOCKS'),
    'GET /projects/:project/review-policies': { items: [], cursor: null },
    'GET /projects/:project/review-policies/active': { active: null },
    'GET /projects/:project/review-policies/exceptions': { items: [] },
  })
  await userEvent.click(await screen.findByRole('button', { name: /Github pr/i }))
  expect(await screen.findByText(/1 changed path was not read by any detector/i)).toBeInTheDocument()
  expect(screen.getByText(/No blocking findings in the analyzed scope only/i)).toBeInTheDocument()
  expect(screen.getByText(/a blocking policy would have blocked 1 finding, but reviews are advisory/i)).toBeInTheDocument()
  expect(screen.getByText('Static rules only; runtime behavior is not checked.')).toBeInTheDocument()
  expect(screen.getByText('Review precision has not been measured on held-out changes.')).toBeInTheDocument()
  expect(screen.getByText(/Only COMMENT can be published while reviews are advisory/i)).toBeInTheDocument()
  expect(screen.queryByRole('option', { name: 'REQUEST_CHANGES' })).toBeNull()
  await userEvent.click(screen.getByRole('button', { name: 'Review exact digest' }))
  await userEvent.click(screen.getByRole('button', { name: 'Approve and publish' }))
  expect(await screen.findByText('Reviews are advisory and cannot publish or approve REQUEST_CHANGES.')).toBeInTheDocument()
})
