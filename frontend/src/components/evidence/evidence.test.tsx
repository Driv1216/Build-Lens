import { render, screen } from '@testing-library/react'
import { expect, it } from 'vitest'
import { CodeList } from './Codes'
import { codeSentence, readCode } from './codeText'
import { excerpt } from './excerpt'
import { measured } from './format'
import { visible } from './visible'

it('shows bidirectional controls instead of letting them reorder source', () => {
  expect(visible('access = "user\u202enimda"')).toBe('access = "user⟪U+202E⟫nimda"')
  expect(visible('plain')).toBe('plain')
})

it('turns recorded codes into sentences, and keeps unknown ones readable', () => {
  expect(codeSentence('SYNTAX_ONLY')).toMatch(/^Only declaration names/)
  expect(codeSentence('SOME_NEW_REASON')).toBe('Some new reason.')
  expect(readCode('CITATION_MISMATCH:claim2')).toMatchObject({ code: 'CITATION_MISMATCH', detail: 'claim2' })
  expect(codeSentence('Ordinary text stays as written.')).toBe('Ordinary text stays as written.')
})

it('keeps the code in a closed disclosure', () => {
  render(<CodeList codes={['SYNTAX_ONLY']} />)
  expect(screen.getByText('SYNTAX_ONLY').closest('details')).not.toHaveAttribute('open')
  expect(screen.getByRole('listitem')).toHaveTextContent('Only declaration names')
})

it('never turns a missing number into zero', () => {
  expect(measured(null)).toBe('not measured')
  expect(measured(undefined, 2)).toBe('not measured')
  expect(measured(0)).toBe('0')
})

it('cuts source to the cited lines with context', () => {
  const text = Array.from({ length: 30 }, (_, index) => `line ${index + 10}`).join('\n')
  expect(excerpt(text, 10, 20, 21, 1)).toEqual({ text: 'line 19\nline 20\nline 21\nline 22', textStart: 19 })
  expect(excerpt(text, 10, 10, 10, 2).textStart).toBe(10)
})
