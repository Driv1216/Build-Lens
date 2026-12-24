import { useInfiniteQuery, useMutation, useQueryClient, type QueryKey } from '@tanstack/react-query'
import type { Cursor } from '../../api/build'
import type { Tone } from '../../ui'

/** A cursor-paged list, newest first, as one array. */
export function useCursorList<T>(queryKey: QueryKey, load: (cursor: string | null, signal: AbortSignal) => Promise<Cursor<T>>, enabled = true) {
  return useInfiniteQuery({
    queryKey, enabled, initialPageParam: null as string | null,
    queryFn: ({ pageParam, signal }) => load(pageParam, signal),
    getNextPageParam: page => page.cursor ?? undefined,
    select: data => data.pages.flatMap(page => page.items),
  })
}

/**
 * One write. Whatever the answer, everything below `changed` is read again, because a lost answer
 * says nothing about whether the write happened.
 */
export function useWrite<Input, Result>(work: (input: Input) => Promise<Result>, options: {
  changed: readonly QueryKey[]; onSuccess?: (result: Result, input: Input) => void
}) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: work,
    onSuccess: options.onSuccess,
    onSettled: () => Promise.all(options.changed.map(queryKey => client.invalidateQueries({ queryKey }))),
  })
}

const stamp = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' })
export const when = (iso: string | null | undefined) => {
  const time = iso ? Date.parse(iso) : NaN
  return Number.isNaN(time) ? 'Not recorded' : stamp.format(time)
}
/** `STABLE_CODE` or `snake_case` as a phrase, for values this build does not know by name. */
export const phrase = (value: string) => {
  const text = value.replaceAll('_', ' ').toLowerCase()
  return text.charAt(0).toUpperCase() + text.slice(1)
}
export const plural = (count: number, noun: string, many = `${noun}s`) => `${count.toLocaleString()} ${count === 1 ? noun : many}`
export type Word = { word: string; tone: Tone }
