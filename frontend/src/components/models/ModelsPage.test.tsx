import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, test } from 'vitest'
import { PROJECT } from '../../test/data'
import { renderApp } from '../../test/render'

test('routing off still explains every rejection and keeps unknown usage distinct from zero', async () => {
  const { server } = renderApp('/p/' + PROJECT + '/models', {
    'GET /models/catalog': { revision: 2, routing_enabled: false, routed_tasks: ['planning'], models: [
      { key: 'local/a', enabled: true, capabilities: [], context_tokens: 1024, max_output_tokens: 256, locality_label: 'loopback' }] },
    'GET /projects/:project/routing/policy': { active: { revision: 1, catalog_changed: true, rules: [], inactive_tasks: [] } },
    'GET /projects/:project/routing/decisions': { limit: 20, items: [{ id: 'd', task: 'planning', reason: 'OPERATOR_PINNED', selected: 'local/a',
      usage: [{ outcome: 'completed', input_tokens: 0, output_tokens: null, actual_usd: null }] }] },
    'POST /projects/:project/routing/explain': { selected: null, reason: 'NO_QUALIFIED_ROUTE',
      candidates: [{ key: 'local/a', eligible: false, reasons: ['PRICE_UNKNOWN', 'NOT_QUALIFIED'], qualification: 'unqualified', locality: 'loopback_unattested' },
        { key: 'cloud/b', eligible: false, reasons: ['CONTEXT_TOO_SMALL'], qualification: 'stale', locality: 'cloud' }] },
  })
  expect(await screen.findByText('BUILDLENS_MODEL_ROUTING_ENABLED=false')).toBeInTheDocument()
  expect(await screen.findByText(/Input 0 · Output not measured · Cost Unknown/)).toBeInTheDocument()
  expect(await screen.findByText(/Inactive. The catalog changed/)).toBeInTheDocument()
  await userEvent.type(screen.getByLabelText('Input token bound'), '350')
  await userEvent.type(screen.getByLabelText('Output token limit'), '20')
  await userEvent.click(screen.getByText('Preview route'))
  expect(await screen.findByText(/Price unknown · No qualifying comparison/)).toBeInTheDocument()
  expect(screen.getByText('Context window too small')).toBeInTheDocument()
  expect(server.called('POST', /explain$/)[0].body).toEqual({ task: 'planning', needs: ['json_schema'], disclosure: 'approval_required', input_tokens_upper: 350, max_output_tokens: 20 })
  expect(server.unknown).toEqual([])
})
