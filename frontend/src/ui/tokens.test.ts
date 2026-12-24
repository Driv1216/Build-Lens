import { describe, expect, it } from 'vitest'

const files = import.meta.glob<string>(['../**/*.css', '../**/*.tsx', '!../**/*.test.tsx'], { query: '?raw', import: 'default', eager: true })
const css = files['./tokens.css'] ?? files['../ui/tokens.css']
const tokens = new Map([...css.matchAll(/--([\w-]+): light-dark\((#[0-9A-F]{6}), (#[0-9A-F]{6})\)/gi)].map(match => [match[1], [match[2], match[3]]]))

function luminance(hex: string): number {
  const [r, g, b] = [1, 3, 5].map(at => {
    const value = parseInt(hex.slice(at, at + 2), 16) / 255
    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4
  })
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}
function contrast(a: string, b: string): number {
  const [low, high] = [luminance(a), luminance(b)].sort((x, y) => x - y)
  return (high + 0.05) / (low + 0.05)
}

const grounds = ['bg', 'surface', 'sunken', 'selected']
/** Text needs 4.5:1. Control borders, the focus ring and chart marks need 3:1. */
const PAIRS: [string, string, number][] = [
  ...grounds.flatMap(ground => ['text', 'muted', 'accent'].map((ink): [string, string, number] => [ink, ground, 4.5])),
  ...['ok', 'warn', 'fail'].flatMap(tone => [[tone, 'surface', 4.5], [tone, `${tone}-bg`, 4.5], ['text', `${tone}-bg`, 4.5]] as [string, string, number][]),
  ['text', 'mark', 4.5], ['muted', 'mark', 4.5], ['surface', 'accent', 4.5],
  ...['bg', 'surface', 'sunken'].flatMap(ground => [['control', ground, 3], ['focus', ground, 3]] as [string, string, number][]),
  ...['data-1', 'data-2', 'data-3'].flatMap(mark => [[mark, 'surface', 3], [mark, 'sunken', 3]] as [string, string, number][]),
]

describe('design tokens', () => {
  it.each(PAIRS)('%s on %s reaches %s:1 in both themes', (ink, ground, needed) => {
    for (const theme of [0, 1]) {
      const [a, b] = [tokens.get(ink)?.[theme], tokens.get(ground)?.[theme]]
      expect(a, ink).toBeDefined()
      expect(b, ground).toBeDefined()
      expect(contrast(a!, b!), `${ink} on ${ground}, ${theme ? 'dark' : 'light'}`).toBeGreaterThanOrEqual(needed)
    }
  })

  it('is the only place a colour is written', () => {
    const found = Object.entries(files).filter(([name, text]) => !name.endsWith('tokens.css') && /(?<![\w&/])#[0-9a-f]{3,8}\b|\brgba?\(|\bhsla?\(/i.test(text))
    expect(found.map(([name]) => name)).toEqual([])
  })

  it('never sets text below 12 px', () => {
    const sheets = Object.entries(files).filter(([name]) => name.endsWith('.css'))
    expect(sheets.filter(([, text]) => text.length > 0).length).toBeGreaterThan(10)
    for (const [name, text] of sheets) {
      for (const match of text.matchAll(/font(?:-size)?:[^;{}]*?(?<![\d.])(\d*\.?\d+)(px|rem|em)/g)) {
        expect(Number(match[1]) * (match[2] === 'px' ? 1 : 16), `${name}: ${match[0]}`).toBeGreaterThanOrEqual(12)
      }
    }
  })
})
