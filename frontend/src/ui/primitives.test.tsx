import { useState } from 'react'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { describe, expect, it, vi } from 'vitest'
import { ApprovalSheet, DataTable, Dialog, ExhibitRef, Popover, SourceLines, Tabs, TextField, TierMark, type ApprovalRequest } from '.'
import { address, Providers } from '../test/render'

describe('Field', () => {
  it('ties its label, hint and error to the input', () => {
    render(<TextField label="Name" hint="Shown to you" error="Required" defaultValue="" />)
    const input = screen.getByRole('textbox', { name: 'Name' })
    expect(input).toHaveAccessibleDescription(/Shown to you.*Required|Required.*Shown to you/)
    expect(input).toBeInvalid()
  })
})

describe('Tabs', () => {
  it('moves with the arrow keys, renders one panel, and keeps the choice in the address', async () => {
    render(<Providers path="/?keep=1"><Tabs label="Views" tabs={[
      { id: 'a', label: 'First', content: () => 'Panel A' }, { id: 'b', label: 'Second', content: () => 'Panel B' }]} /></Providers>)
    await userEvent.click(screen.getByRole('tab', { name: 'First' }))
    await userEvent.keyboard('{ArrowRight}')
    expect(screen.getByRole('tab', { name: 'Second' })).toHaveFocus()
    expect(screen.getByRole('tabpanel', { name: 'Second' })).toHaveTextContent('Panel B')
    expect(screen.queryByText('Panel A')).not.toBeInTheDocument()
    await userEvent.keyboard('{Home}')
    expect(screen.getByRole('tab', { name: 'First' })).toHaveAttribute('aria-selected', 'true')
    expect(address()).toBe('')
  })
})

describe('Dialog and Popover', () => {
  function Opener() {
    const [open, setOpen] = useState(false)
    return <><button type="button" onClick={() => setOpen(true)}>Open</button><Dialog open={open} title="Sheet" onClose={() => setOpen(false)}><button type="button" onClick={() => setOpen(false)}>Done</button></Dialog></>
  }
  it('returns focus to the control that opened the dialog', async () => {
    render(<Opener />)
    await userEvent.click(screen.getByRole('button', { name: 'Open' }))
    await userEvent.click(screen.getByRole('button', { name: 'Done' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Open' })).toHaveFocus()
  })
  it('closes the popover with Escape and returns focus', async () => {
    render(<Popover label="Menu">{() => <button type="button">Inside</button>}</Popover>)
    const button = screen.getByRole('button', { name: 'Menu' })
    await userEvent.click(button)
    expect(button).toHaveAttribute('aria-expanded', 'true')
    screen.getByRole('button', { name: 'Inside' }).focus()
    await userEvent.keyboard('{Escape}')
    expect(screen.queryByRole('button', { name: 'Inside' })).not.toBeInTheDocument()
    expect(button).toHaveFocus()
  })
})

describe('DataTable', () => {
  it('sorts from the keyboard and keeps missing values last', async () => {
    render(<DataTable caption="Runs" empty="None" rows={[{ n: 2 }, { n: null }, { n: 1 }]} rowKey={row => String(row.n)}
      columns={[{ id: 'n', header: 'Count', cell: row => row.n ?? 'unknown', sortValue: row => row.n }]} />)
    const cells = () => screen.getAllByRole('cell').map(cell => cell.textContent)
    screen.getByRole('button', { name: /Count/ }).focus()
    await userEvent.keyboard('{Enter}')
    expect(cells()).toEqual(['1', '2', 'unknown'])
    await userEvent.keyboard('{Enter}')
    expect(cells()).toEqual(['2', '1', 'unknown'])
    expect(screen.getByRole('columnheader')).toHaveAttribute('aria-sort', 'descending')
  })
})

describe('ApprovalSheet', () => {
  const request: ApprovalRequest = { title: 'Approve the write grant', effect: 'Writes two files.', scope: [{ label: 'Paths', value: 'a.py' }], notProven: ['Tests have not run'], digest: 'a'.repeat(64) }
  const sheet = (value: ApprovalRequest, approve: (digest: string) => void) => <ApprovalSheet request={value} busy={false} onApprove={approve} onRequestChanges={vi.fn()} onClose={vi.fn()} />

  it('approves the digest on screen, never from a text field, and asks again when it changes', async () => {
    const approve = vi.fn()
    const view = render(sheet(request, approve), { wrapper: MemoryRouter })
    expect(screen.getByText('Tests have not run')).toBeInTheDocument()
    await userEvent.type(screen.getByLabelText('Requested changes'), 'smaller{Enter}')
    expect(approve).not.toHaveBeenCalled()
    view.rerender(sheet({ ...request, digest: 'b'.repeat(64) }, approve))
    expect(screen.getByRole('button', { name: 'Approve' })).toBeDisabled()
    await userEvent.click(screen.getByRole('button', { name: 'I have reviewed the new scope' }))
    await userEvent.click(screen.getByRole('button', { name: 'Approve' }))
    expect(approve).toHaveBeenCalledExactlyOnceWith('b'.repeat(64))
  })
})

describe('evidence', () => {
  it('says provenance in words and names exhibits by their source', () => {
    render(<><TierMark tier="inferred" /><ExhibitRef number={2} target={{ locator: 'app/a.py', start: 4, end: 9 }} onOpen={vi.fn()} />
      <SourceLines label="Source" text={'one\ntwo'} start={4} cited={new Set([5])} /></>)
    expect(screen.getByText('Inferred')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Exhibit 2, app/a.py lines 4–9' })).toHaveTextContent('E2')
    expect(document.querySelector('li.cited')).toHaveTextContent('5two')
  })
})
