import { screen, waitFor } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { CHECKS } from './test/checks'
import { renderApp } from './test/render'

it.each(CHECKS)('$name opens with one heading, its data, and no undescribed request', async ({ path, routes, heading, shows }) => {
  const errors = vi.spyOn(console, 'error').mockImplementation(() => undefined)
  const { server } = renderApp(path, routes)
  await waitFor(() => expect(screen.getAllByText(shows, { exact: true }).length).toBeGreaterThan(0))
  expect(screen.getAllByRole('heading', { level: 1 }).map(item => item.textContent)).toEqual([heading])
  expect(server.unknown).toEqual([])
  expect(errors.mock.calls).toEqual([])
})
