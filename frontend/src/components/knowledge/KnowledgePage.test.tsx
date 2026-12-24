import { fireEvent, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it } from 'vitest'
import { PROJECT, snapshot } from '../../test/data'
import { renderApp } from '../../test/render'
import { paired } from '../../test/server'

it('binds teaching to the selected step and discards previews on navigation', async () => {
  const { server } = renderApp('/p/' + PROJECT + '/explain?kind=build&run=b', { ...paired,
    'POST /projects/:project/knowledge/trace': {
      manifest: 'm', qualification: 'Sequence alone cannot prove causation.', gaps: [], links: [],
      timeline: [
        { title: 'Selected strategy', ref: { kind: 'plan' }, summary: 'Small change', recorded_rationale: 'Limit churn' },
        { title: 'Edited', ref: { kind: 'build' }, summary: 'ready', before: 'abc' },
      ],
    },
    'POST /projects/:project/knowledge/teach': { attempt: 'a', confirmation: 'digest', exact: 'outbound preview',
      route: { key: 'cloud/model', qualification: 'qualified', reason: 'CHEAPEST_QUALIFIED', locality: 'cloud' } },
  })
  await userEvent.click(await screen.findByText('Open linked run'))
  await screen.findByText('Limit churn')
  fireEvent.change(screen.getByLabelText('Question'), { target: { value: 'Why was it changed?' } })
  await userEvent.click(screen.getByText('Preview exact request'))
  await screen.findByText('outbound preview')
  await userEvent.click(screen.getByText('Review model request'))
  await screen.findByText(/cheapest, qualified, cloud/)
  await userEvent.click(screen.getByText('Cancel'))
  await userEvent.click(screen.getByText('Next'))
  expect(screen.queryByText('Review model request')).not.toBeInTheDocument()
  expect(screen.getByText('No rationale recorded for this step.')).toBeInTheDocument()
  expect(server.called('POST', /knowledge/)).toHaveLength(2)
})

it('checks claims against the shell snapshot', async () => {
  const { server } = renderApp('/p/' + PROJECT + '/claims', { ...paired, 'POST /projects/:project/knowledge/search': [] })
  await userEvent.type(await screen.findByLabelText('Symbol or file'), 'service.py')
  await userEvent.click(screen.getByText('Find evidence'))
  expect(server.called('POST', /knowledge\/search/)[0].body).toEqual({ snapshot: snapshot.id, query: 'service.py' })
  await screen.findByText(/Absence is unproven/)
})
