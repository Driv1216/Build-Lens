import { QueryClient } from '@tanstack/react-query'
import { ApiError } from './http'

/** Content addressed by a pinned run or digest cannot change: `useQuery({ ...pinned, ... })`. */
export const pinned = { staleTime: Infinity } as const

/** The impact service answers one request at a time, and an analysis may take four seconds. */
const isBusy = (error: unknown) => error instanceof ApiError && error.code === 'IMPACT_BUSY'

function retryRead(failures: number, error: unknown): boolean {
  if (isBusy(error)) return failures < 8
  return failures < 2 && error instanceof ApiError && error.kind === 'offline'
}

/**
 * Reads retry twice when the API did not respond, and wait while impact analysis is busy. Writes never retry. Everything not pinned
 * is stale at once. Only readiness, jobs and the session opt in to a refetch on focus.
 * `networkMode: always` because the API is on this machine, whatever the browser says about
 * the internet connection.
 */
export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        retry: retryRead,
        retryDelay: (attempt, error) => isBusy(error) ? 700 : attempt === 0 ? 1000 : 3000,
        staleTime: 0,
        refetchOnWindowFocus: false,
        refetchOnReconnect: false,
        networkMode: 'always',
      },
      mutations: { retry: false, networkMode: 'always' },
    },
  })
}

/** 1 s while something runs, 2 s after 10 s, 5 s after 60 s. A hidden tab does not poll. */
export function pollInterval(elapsedMs: number): number {
  if (elapsedMs < 10_000) return 1000
  return elapsedMs < 60_000 ? 2000 : 5000
}
