import { describe, expect, it } from 'vitest'
import { LEGACY_PATHS, PAGES, TOOLS, legacyTarget, pageHref, pageOf, toolOf } from './routes'

describe('addresses', () => {
  it('encodes every value', () => {
    const href = pageHref('p/1', 'flows', { entry: 'scope:app/api.py#m.2?x=1&y', step: '', snapshot: undefined })
    expect(href).toBe('/p/p%2F1/flows?entry=scope%3Aapp%2Fapi.py%23m.2%3Fx%3D1%26y')
    expect(new URL(href, 'http://x').searchParams.get('entry')).toBe('scope:app/api.py#m.2?x=1&y')
  })

  it('recognises project pages and nothing else', () => {
    expect(pageOf('/p/one')).toBe('home')
    expect(pageOf('/p/one/lab/runs')).toBe('lab')
    expect(pageOf('/p/one/chat/3f')).toBe('chat')
    expect(pageOf('/p/one/nothing')).toBeNull()
    expect(pageOf('/')).toBeNull()
  })

  it('lists every page once, and every tool in one group', () => {
    expect(new Set(PAGES.map(page => page.id)).size).toBe(PAGES.length)
    expect(TOOLS.map(group => group.label)).toEqual(['Code', 'Checks', 'Knowledge', 'Project'])
    expect(toolOf('search')?.label).toBe('Browse code')
    expect(toolOf('plan')).toBeNull()
  })
})

describe('old addresses', () => {
  it.each([
    ['/flows', '?project=one&snapshot=s&entry=scope%3Aa%23b', '/p/one/flows?snapshot=s&entry=scope%3Aa%23b'],
    ['/lab/runs', '?project=one', '/p/one/lab/runs'],
    ['/build/', '?project=one&run=r', '/p/one/build?run=r'],
  ])('%s%s moves to %s', (path, search, target) => expect(legacyTarget(path, search, 'last')).toBe(target))

  it('uses the last project when the address names none, and gives up without one', () => {
    expect(legacyTarget('/reviews', '', 'last')).toBe('/p/last/reviews')
    expect(legacyTarget('/reviews', '', null)).toBeNull()
  })

  it('covers every page that existed before', () => {
    for (const path of ['explore', 'architecture', 'flows', 'impact', 'plan', 'investigate', 'build', 'lab', 'runs', 'evaluations', 'failures', 'artifacts', 'visual', 'explain', 'claims', 'memory', 'integrations', 'skills', 'reviews']) {
      expect(LEGACY_PATHS).toContain(path)
    }
  })
})
