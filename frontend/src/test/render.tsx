import type { ReactNode } from 'react'
import { QueryClientProvider } from '@tanstack/react-query'
import { render } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router'
import { vi } from 'vitest'
import { AppRoutes } from '../App'
import { createQueryClient } from '../api/query'
import { SessionProvider } from '../session/SessionProvider'
import { StubServer, type StubRoutes } from './server'

function Address() {
  const { pathname, search } = useLocation()
  return <output data-testid="address">{pathname + search}</output>
}
export const address = () => document.querySelector('[data-testid="address"]')?.textContent ?? ''

/** The real app at one address, against a stub API. */
export function renderApp(path: string, routes: StubRoutes = {}) {
  const server = new StubServer(routes)
  vi.stubGlobal('fetch', server.fetch)
  const client = createQueryClient()
  const view = render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[path]}><AppRoutes /><Address /></MemoryRouter></QueryClientProvider>)
  return { ...view, server, client }
}

/** One page or component with a router, a query client and, unless `session` is false, a session. */
export function Providers({ path = '/', session = true, children }: { path?: string; session?: boolean; children: ReactNode }) {
  const client = createQueryClient()
  return <QueryClientProvider client={client}><MemoryRouter initialEntries={[path]}>{session ? <SessionProvider>{children}</SessionProvider> : children}</MemoryRouter></QueryClientProvider>
}
