import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { Comparison, Registration } from './EvaluationForms'

describe('Experiment controls', () => {
  it('keeps replay controls separate from fresh trial configuration', () => {
    const submit = vi.fn()
    render(<Registration id="revision" family="investigation" replay={['failure','control']} regression send={submit} />)
    fireEvent.click(screen.getByText('Register an experiment'))
    expect(screen.queryByLabelText('Repeated trials')).toBeNull()
    fireEvent.change(screen.getByLabelText(/Environment digest/), {target:{value:'d'.repeat(64)}})
    fireEvent.click(screen.getByText('Freeze trial matrix'))
    expect(submit).toHaveBeenCalledWith('register',expect.objectContaining({
      dataset:'revision',repeats:1,cutoff:50,arms:[{name:'failure'},{name:'control'}],
    }))
  })

  it('shows unresolved trial counts without displaying a zero failure bound', () => {
    render(<Comparison value={{decision:'inconclusive',expected:4,unresolved:2,paired_clusters:0,
      delta:null,ci95:null,qualification:'Incomplete evidence',
      arms:{baseline:{counts:{pass:2,error:2},any_pass:null,all_pass:null,cluster_count:1,zero_failure_upper_95:null}}}} />)
    expect(screen.getByText(/2 unresolved/)).toBeInTheDocument()
    expect(screen.queryByText(/upper failure bound/)).toBeNull()
  })
})
