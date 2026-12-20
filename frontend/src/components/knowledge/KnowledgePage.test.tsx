import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { expect, it, vi } from 'vitest'
import { operatorRequest } from '../../api/build'
import KnowledgePage from './KnowledgePage'

vi.mock('../../api/build', () => ({
  currentSession: async () => ({ project: 'p', csrf: 'test', expires_in_seconds: 300 }),
  operatorRequest: vi.fn(),
}))

it('binds teaching to the selected step and discards previews on navigation', async () => {
  vi.mocked(operatorRequest).mockResolvedValueOnce({
    manifest: 'm', qualification: 'Sequence alone cannot prove causation.', gaps: [], links: [],
    timeline: [
      {title:'Selected strategy',ref:{kind:'plan'},summary:'Small change',recorded_rationale:'Limit churn'},
      {title:'Edited',ref:{kind:'build'},summary:'ready',before:'abc'},
    ],
  }).mockResolvedValueOnce({attempt:'a',confirmation:'digest',exact:'outbound preview'})
  render(<MemoryRouter initialEntries={['/explain?project=p&kind=build&run=b']}><KnowledgePage page="explain" /></MemoryRouter>)
  fireEvent.click(await screen.findByText('Open linked run'))
  expect(await screen.findByText('Limit churn')).toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('Question'),{target:{value:'Why was it changed?'}})
  fireEvent.click(screen.getByText('Preview exact request'))
  expect(await screen.findByText('outbound preview')).toBeInTheDocument()
  fireEvent.click(screen.getByText('Next'))
  expect(screen.queryByText('Approve once and send')).not.toBeInTheDocument()
  expect(screen.getByText('No rationale recorded for this step.')).toBeInTheDocument()
  expect(operatorRequest).toHaveBeenCalledTimes(2)
})

it('withholds linked records from another paired project',async () => {
  render(<MemoryRouter initialEntries={['/explain?project=other&run=b']}><KnowledgePage page="explain" /></MemoryRouter>)
  expect(await screen.findByRole('alert')).toHaveTextContent('differs')
  expect(screen.queryByText('Open linked run')).not.toBeInTheDocument()
})
