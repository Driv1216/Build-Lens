import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { expect, test, vi } from 'vitest'
import { buildRequest, type BuildRun } from '../../api/build'
import { RuntimeScenarioPanel } from './RuntimeScenarioPanel'

vi.mock('../../api/build', () => ({ buildRequest: vi.fn() }))

test('opening a recorded scenario only reads it and leaves expected values for separate approval', async () => {
  vi.mocked(buildRequest).mockReset().mockResolvedValue({ job: { recipe: 'browser_scenario' },
    source_revision: 'revision', source_attempt: 'attempt', scenario_digest: 'digest',
    oracle: null, oracle_review_required: true, coverage: 'Recorded actions only' })
  render(<RuntimeScenarioPanel state={{ status: 'ready', grant: { run: 'run' } } as BuildRun}
    session={{ project: 'project', csrf: 'csrf', expires_in_seconds: 3600 }} />)
  expect(buildRequest).not.toHaveBeenCalled()
  expect(screen.getByRole('button', { name: 'Run reviewed scenario' })).toBeDisabled()
  fireEvent.change(screen.getByLabelText('Runtime attempt'), { target: { value: 'attempt' } })
  fireEvent.click(screen.getByRole('button', { name: 'Review recorded scenario' }))
  await waitFor(() => expect(buildRequest).toHaveBeenCalledWith('project', 'run',
    'diagnostics/attempt/scenario', 'csrf'))
  expect(buildRequest).toHaveBeenCalledTimes(1)
  expect(await screen.findByText(/Define the expected observations in Verify/)).toBeInTheDocument()
})
