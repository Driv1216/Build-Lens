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

  it('shows mechanics_only reports with notice and counts only, without NaN or pass styling', () => {
    render(<Comparison value={{
      decision: 'mechanics_only',
      qualification: 'Scripted responses. This does not measure agent quality.',
      expected: 4,
      completed: 3,
      budget_conserved: 3,
      budget_exhausted: 1,
      handoffs_valid: 2,
      replay_hits: 9,
      replay_misses: 0,
    }} />)
    expect(screen.getByText('Mechanics only')).toBeInTheDocument()
    expect(screen.getByText('Not a quality result')).toBeInTheDocument()
    expect(screen.getByText('Scripted responses. This does not measure agent quality.')).toBeInTheDocument()
    expect(screen.getByText('Expected trials · 4')).toBeInTheDocument()
    expect(screen.getByText('Completed · 3')).toBeInTheDocument()
    expect(screen.getByText('Budget conserved · 3')).toBeInTheDocument()
    expect(screen.getByText('Budget exhausted · 1')).toBeInTheDocument()
    expect(screen.getByText('Handoffs valid · 2')).toBeInTheDocument()
    expect(screen.getByText('Replay hits · 9')).toBeInTheDocument()
    expect(screen.getByText('Replay misses · 0')).toBeInTheDocument()
    expect(screen.queryByText(/NaN/)).toBeNull()
    expect(screen.queryByText(/percentage points/)).toBeNull()
    expect(screen.queryByText(/Any trial passed/)).toBeNull()
    expect(screen.queryByText(/95% interval/)).toBeNull()
  })

  it('shows absent fields on older paired reports as not reported without NaN', () => {
    render(<Comparison value={{
      decision: 'inconclusive',
      expected: 6,
      unresolved: 0,
      paired_clusters: 3,
      ci95: null,
      qualification: 'Older retained report.',
      arms: { baseline: { counts: { pass: 3 }, any_pass: 1, all_pass: 1, cluster_count: 3, zero_failure_upper_95: null } },
    }} />)
    expect(screen.getByText('Reason · not reported')).toBeInTheDocument()
    expect(screen.getByText(/Estimator not reported/)).toBeInTheDocument()
    expect(screen.getByText(/Smallest resolvable margin · not reported/)).toBeInTheDocument()
    expect(screen.getByText('Decision qualifiers · not reported')).toBeInTheDocument()
    expect(screen.queryByText(/NaN/)).toBeNull()
    expect(screen.queryByText(/percentage points/)).toBeNull()
  })

  it('shows resolution at registration and reason, estimator, smallest margin and qualifiers on reports', () => {
    const { unmount } = render(<Registration id="revision" family="retrieval" replay={[]} regression={false}
      send={vi.fn()} resolution={{ clusters: 12, single_trial: 0.25, repeated_trials: 0.265 }} />)
    expect(screen.getByText(/12 independent clusters/)).toBeInTheDocument()
    expect(screen.getByText(/25.0% \(single trial\)/)).toBeInTheDocument()
    expect(screen.getByText(/26.5% \(repeated trials\)/)).toBeInTheDocument()
    unmount()

    render(<Comparison value={{
      decision: 'noninferior',
      reason: 'LOSS_ABOVE_MARGIN_EXCLUDED',
      estimator: 'cluster-percentile-bootstrap.v0',
      smallest_resolvable_margin: null,
      decision_qualifiers: ['holdout_reused', 'legacy_estimator'],
      expected: 20, unresolved: 0, paired_clusters: 10, delta: 0, ci95: [-0.01, 0.02],
      qualification: 'Recorded trials only.',
      arms: { baseline: { counts: { pass: 10 }, any_pass: 1, all_pass: 1, cluster_count: 10, zero_failure_upper_95: null } },
    }} />)
    expect(screen.getByText(/Loss above margin excluded/)).toBeInTheDocument()
    expect(screen.getByText('cluster-percentile-bootstrap.v0')).toBeInTheDocument()
    expect(screen.getByText(/Smallest resolvable margin · not resolvable/)).toBeInTheDocument()
    expect(screen.getByText('Holdout reused across registrations')).toBeInTheDocument()
    expect(screen.getByText(/Legacy estimator/)).toBeInTheDocument()
  })
})
