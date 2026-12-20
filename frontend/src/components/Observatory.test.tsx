import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { Timeline } from './Observatory'

const row = {id:'trace', created_at:'2026-01-01', fingerprint:'digest'}

describe('Native evidence timeline', () => {
  it('keeps historical gaps explicit without constructing timing', () => {
    render(<Timeline record={{...row,payload:{spans:[],gaps:['durations_unknown']}}} select={vi.fn()} />)
    expect(screen.getByText('durations unknown')).toBeInTheDocument()
    expect(screen.getByText(/No measured spans/)).toBeInTheDocument()
    expect(screen.queryByText(/0.00 ms/)).toBeNull()
  })

  it('anchors investigation to the selected span and displays unavailable usage', () => {
    const span = {id:'s',parent:null,operation:'ask.ask',duration_ns:2000000,offset_ns:0,exclusive_ns:null,status:'returned'}
    const select = vi.fn()
    render(<Timeline record={{...row,payload:{spans:[span],events:[{kind:'usage',span:'s',attributes:{}}]}}} select={select} />)
    expect(screen.getByText(/Cost unknown/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button',{name:/ask.ask/}))
    expect(screen.getByText(/Exclusive time unknown/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button',{name:'Investigate this span'}))
    expect(select).toHaveBeenCalledWith(span)
  })
})
