import { afterEach, describe, expect, it, vi } from 'vitest'
import { request } from './client'
import { ApiError, http, onUnpaired, setCsrf, withQuery, type FailureKind } from './http'

const answer = (status: number, detail: unknown, headers?: HeadersInit) =>
  vi.stubGlobal('fetch', vi.fn().mockImplementation(async () => new Response(JSON.stringify({ detail }), { status, headers })))
const sent = (index = 0) => vi.mocked(fetch).mock.calls[index][1] as RequestInit
const headers = (index = 0) => new Headers(sent(index).headers)
const failure = async (promise: Promise<unknown>) => promise.then(() => { throw new Error('expected a failure') }, (error: unknown) => error as ApiError)

afterEach(() => vi.unstubAllGlobals())

describe('requests', () => {
  it('reads without a Content-Type and never sends the CSRF token with one', async () => {
    setCsrf('token'); answer(200, null)
    await http.get('/projects', { query: { q: 'a&b', empty: '', offset: 0 } })
    expect(vi.mocked(fetch).mock.calls[0][0]).toBe('/api/v1/projects?q=a%26b&offset=0')
    expect(headers().has('Content-Type')).toBe(false)
    expect(headers().has('X-Build-CSRF')).toBe(false)
  })

  it('sends JSON and the paired token with every mutation, including the older modules', async () => {
    setCsrf('token'); answer(200, null)
    await http.post('/projects/p/x', { a: 1 })
    await request('/projects/p/y', { method: 'POST', body: '{}' })
    for (const index of [0, 1]) {
      expect(headers(index).get('Content-Type')).toBe('application/json')
      expect(headers(index).get('X-Build-CSRF')).toBe('token')
      expect(sent(index).credentials).toBe('same-origin')
    }
  })

  it('appends to an address that already has a query', () => {
    expect(withQuery('/x?run=1', { offset: 50 })).toBe('/x?run=1&offset=50')
  })
})

describe('failures', () => {
  it.each<[number, unknown, FailureKind]>([
    [401, { code: 'BUILD_OPERATOR_REQUIRED', message: 'Pair' }, 'unpaired'],
    [403, { code: 'BUILD_OPERATOR_SESSION_REQUIRED', message: 'Pair' }, 'unpaired'],
    [400, { code: 'X', message: 'x', kind: 'expired_pairing' }, 'unpaired'],
    [503, { code: 'BUILD_DISABLED', message: 'Off' }, 'disabled'],
    [404, { code: 'SNAPSHOT_NOT_FOUND', message: 'None' }, 'not_found'],
    [409, { code: 'SEMANTIC_CATALOG_STALE', message: 'Old' }, 'prerequisite'],
    [409, { code: 'REVISION_CONFLICT', message: 'Moved' }, 'conflict'],
    [403, { code: 'EFFECT_DENIED', message: 'No' }, 'refused'],
    [422, [{ loc: ['body', 'name'], msg: 'Field required' }], 'invalid'],
    [500, null, 'server'],
  ])('maps %i %j to %s', async (status, detail, kind) => {
    answer(status, detail)
    expect((await failure(http.get('/x'))).kind).toBe(kind)
  })

  it('keeps the server message, and prints it without a class name', async () => {
    answer(409, { code: 'CURRENT_CONTENT_UNAVAILABLE', message: 'Regenerate evidence.' })
    const error = await failure(http.get('/x'))
    expect(String(error)).toBe('Regenerate evidence.')
    expect(error).toMatchObject({ status: 409, code: 'CURRENT_CONTENT_UNAVAILABLE' })
  })

  it('names the field of a validation failure', async () => {
    answer(422, [{ loc: ['body', 'name'], msg: 'Field required' }])
    expect((await failure(http.get('/x'))).message).toBe('name: Field required')
  })

  it('keeps what a terminal-only refusal needs: the digest and the exact body', async () => {
    answer(403, { code: 'T', message: 'Use a terminal', kind: 'terminal_auth_required', confirmation_digest: 'abc' })
    const error = await failure(http.post('/x', { request_id: 'r1' }))
    expect(error).toMatchObject({ terminalOnly: true, confirmationDigest: 'abc', requestId: 'r1' })
  })

  it('reports a server that does not respond, and leaves an abort alone', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')))
    const error = await failure(http.get('/x'))
    expect(error).toMatchObject({ kind: 'offline', message: 'BuildLens did not respond. Check that the local API is running.' })
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new DOMException('Aborted', 'AbortError')))
    expect(await failure(http.get('/x'))).toBeInstanceOf(DOMException)
  })

  it('tells the session owner about a refused session, except from the session routes', async () => {
    const listener = vi.fn(); const stop = onUnpaired(listener)
    answer(401, { code: 'BUILD_OPERATOR_REQUIRED', message: 'Pair' })
    await failure(http.get('/build-sessions/current'))
    expect(listener).not.toHaveBeenCalled()
    await failure(http.get('/projects/p/builds/r'))
    expect(listener).toHaveBeenCalledOnce()
    stop()
  })
})
